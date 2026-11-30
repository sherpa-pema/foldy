"""End-to-end integration tests for IngestAgent, deduplication, stem grouping, and probe."""

from __future__ import annotations

import os
from pathlib import Path
import pytest

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.hasher import compute_blake3_hash
from archive_org.ingest.pipeline import IngestAgent


def snapshot_directory_state(root: Path) -> dict[str, tuple[int, float, str]]:
    """Record relative path, file size, mtime, and BLAKE3 hash for all files."""
    state = {}
    for p in root.rglob("*"):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            stat = p.stat()
            h = compute_blake3_hash(p)
            state[rel] = (stat.st_size, stat.st_mtime, h)
    return state


def test_full_synthetic_ingest_and_read_only_guarantee(synthetic_drive: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "test_ingest.db"
    db_mgr = DatabaseManager(db_path)
    config = AppConfig()
    agent = IngestAgent(db_mgr, config)

    # 1. Snapshot directory state before scan
    before_state = snapshot_directory_state(synthetic_drive)
    assert len(before_state) >= 8  # 4 burst + 3 group + 2 dup + 2 video

    # 2. First Ingest Run
    stats1 = agent.ingest_drive(synthetic_drive, drive_label="TEST_DRIVE_01")
    assert stats1.total_scanned >= 8
    assert stats1.newly_ingested >= 8
    assert stats1.already_ingested_skipped == 0
    assert stats1.errors == 0
    assert stats1.duplicates_detected >= 1
    assert stats1.bursts_detected >= 1

    # 3. Verify Strict Read-Only Rule: assert 100% identical filesystem state
    after_first_scan_state = snapshot_directory_state(synthetic_drive)
    assert before_state == after_first_scan_state, "Strict Read-Only Rule violated: files were modified!"

    with db_mgr.transaction() as conn:
        cur = conn.cursor()

        # Check Stem Grouping: DSC_0100.jpg, DSC_0100.dng, DSC_0100.xmp must share group_id
        cur.execute(
            """
            SELECT rel_path, group_id, media_type
            FROM assets
            WHERE file_name LIKE 'DSC_0100%'
            """
        )
        group_rows = cur.fetchall()
        assert len(group_rows) == 3
        group_ids = set(r["group_id"] for r in group_rows)
        assert len(group_ids) == 1, f"Stem group mismatch: {group_rows}"
        assert None not in group_ids

        # Check Exact Cross-Folder Duplicate Detection
        cur.execute(
            """
            SELECT id, rel_path, is_duplicate_of_asset_id, omni_tag_status
            FROM assets
            WHERE file_name IN ('lion_01.jpg', 'lion_copy.jpg')
            ORDER BY id ASC
            """
        )
        dup_rows = cur.fetchall()
        assert len(dup_rows) == 2
        canonical = dup_rows[0]
        copy_asset = dup_rows[1]
        assert canonical["is_duplicate_of_asset_id"] is None
        assert copy_asset["is_duplicate_of_asset_id"] == canonical["id"]
        assert copy_asset["omni_tag_status"] == "skipped_duplicate"

        # Check Video & Audio Probe
        cur.execute(
            """
            SELECT file_name, has_audio, video_codec, audio_codec
            FROM assets
            WHERE media_type = 'video'
            ORDER BY file_name ASC
            """
        )
        video_rows = {r["file_name"]: r for r in cur.fetchall()}
        assert "clip_with_audio.mp4" in video_rows
        assert "clip_silent.mp4" in video_rows
        assert video_rows["clip_with_audio.mp4"]["has_audio"] == 1
        assert video_rows["clip_silent.mp4"]["has_audio"] == 0

        # Check Burst Hero Election: burst_02.jpg must be hero
        cur.execute(
            """
            SELECT file_name, is_burst_hero, omni_tag_status, sharpness_score
            FROM assets
            WHERE file_name LIKE 'burst_0%.jpg'
            ORDER BY file_name ASC
            """
        )
        burst_frames = {r["file_name"]: r for r in cur.fetchall()}
        assert len(burst_frames) == 4
        # burst_02.jpg is sharpest
        assert burst_frames["burst_02.jpg"]["is_burst_hero"] == 1
        assert burst_frames["burst_02.jpg"]["omni_tag_status"] == "pending"

        # The other 3 frames must be non-hero
        for name in ["burst_01.jpg", "burst_03.jpg", "burst_04.jpg"]:
            assert burst_frames[name]["is_burst_hero"] == 0
            assert burst_frames[name]["omni_tag_status"] == "skipped_non_hero"

    # 4. Second Ingest Run: Resumability Verification
    stats2 = agent.ingest_drive(synthetic_drive, drive_label="TEST_DRIVE_01")
    assert stats2.newly_ingested == 0, "Second scan re-ingested files that should have been skipped!"
    assert stats2.already_ingested_skipped == stats1.total_scanned
    assert stats2.errors == 0

    # Verify again: zero modifications to source files
    after_second_scan_state = snapshot_directory_state(synthetic_drive)
    assert before_state == after_second_scan_state, "Strict Read-Only Rule violated after second scan!"
