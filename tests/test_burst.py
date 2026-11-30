"""Tests for photo burst clustering and Laplacian sharpness hero selection."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3
import pytest

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.burst import cluster_and_score_bursts
from archive_org.ingest.drive import register_or_get_drive


def test_burst_clustering_and_hero_election(tmp_path: Path) -> None:
    db_file = tmp_path / "test_burst.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()
    config = AppConfig()

    with mgr.transaction() as conn:
        drive_id = register_or_get_drive(conn, tmp_path, label="BURST_DRIVE")
        cur = conn.cursor()

        # Insert 4 burst frames: Frame 2 is sharpest
        base_time = datetime(2025, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
        mock_phash = "a1b2c3d4e5f60718"
        sharpness_values = [35.0, 185.0, 42.0, 20.0]  # Frame 2 is highest!

        asset_ids = []
        for i in range(4):
            stem = f"frame_{i+1:02d}"
            cur.execute(
                "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, ?, ?)",
                (drive_id, "2025/Mara", stem),
            )
            group_id = cur.lastrowid

            frame_time = (base_time + timedelta(seconds=i * 0.4)).isoformat()
            cur.execute(
                """
                INSERT INTO assets (
                    drive_id, group_id, rel_path, file_name, ext, media_type,
                    file_size, mtime_utc, captured_at_utc, phash, sharpness_score,
                    ingest_status, omni_tag_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ingested', 'pending')
                """,
                (
                    drive_id,
                    group_id,
                    f"2025/Mara/{stem}.jpg",
                    f"{stem}.jpg",
                    ".jpg",
                    "photo",
                    500000,
                    frame_time,
                    frame_time,
                    mock_phash,
                    sharpness_values[i],
                ),
            )
            asset_ids.append(cur.lastrowid)

        # Run burst clustering
        burst_count = cluster_and_score_bursts(conn, drive_id, config)
        assert burst_count == 1

        # Verify burst row
        cur.execute("SELECT id, hero_asset_id, asset_count FROM bursts WHERE drive_id = ?", (drive_id,))
        burst_row = cur.fetchone()
        assert burst_row is not None
        burst_id = burst_row["id"]
        assert burst_row["asset_count"] == 4
        # Frame 2 (index 1) should be hero
        assert burst_row["hero_asset_id"] == asset_ids[1]

        # Verify individual assets
        cur.execute("SELECT id, is_burst_hero, omni_tag_status, burst_id FROM assets WHERE drive_id = ?", (drive_id,))
        rows = {r["id"]: r for r in cur.fetchall()}

        # Hero frame (asset_ids[1])
        hero = rows[asset_ids[1]]
        assert hero["burst_id"] == burst_id
        assert hero["is_burst_hero"] == 1
        assert hero["omni_tag_status"] == "pending"

        # Non-hero frames (0, 2, 3)
        for idx in [0, 2, 3]:
            non_hero = rows[asset_ids[idx]]
            assert non_hero["burst_id"] == burst_id
            assert non_hero["is_burst_hero"] == 0
            assert non_hero["omni_tag_status"] == "skipped_non_hero"


def test_long_burst_two_heroes(tmp_path: Path) -> None:
    db_file = tmp_path / "test_long_burst.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()
    config = AppConfig()

    with mgr.transaction() as conn:
        drive_id = register_or_get_drive(conn, tmp_path, label="LONG_BURST_DRIVE")
        cur = conn.cursor()

        base_time = datetime(2025, 5, 1, 8, 0, 0, tzinfo=timezone.utc)
        mock_phash = "ffff0000aaaa1111"

        # Insert 12 frames (>= 10 threshold)
        for i in range(12):
            stem = f"img_{i:02d}"
            cur.execute(
                "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, ?, ?)",
                (drive_id, "bursts", stem),
            )
            group_id = cur.lastrowid

            frame_time = (base_time + timedelta(seconds=i * 0.3)).isoformat()
            sharpness = 200.0 if i in (3, 7) else 50.0  # Frames 4 and 8 are top sharp
            cur.execute(
                """
                INSERT INTO assets (
                    drive_id, group_id, rel_path, file_name, ext, media_type,
                    file_size, mtime_utc, captured_at_utc, phash, sharpness_score,
                    ingest_status, omni_tag_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ingested', 'pending')
                """,
                (
                    drive_id, group_id, f"bursts/{stem}.jpg", f"{stem}.jpg",
                    ".jpg", "photo", 100000, frame_time, frame_time, mock_phash, sharpness,
                ),
            )

        burst_count = cluster_and_score_bursts(conn, drive_id, config)
        assert burst_count == 1

        cur.execute("SELECT COUNT(*) FROM assets WHERE drive_id = ? AND is_burst_hero = 1", (drive_id,))
        hero_count = cur.fetchone()[0]
        # Should have 2 heroes for a >= 10 shot burst
        assert hero_count == 2
