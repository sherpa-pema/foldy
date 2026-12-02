"""Unit tests for Phase 1.5: required suggested_filename, force_retag, skip_summary, and single-asset retag."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from archive_org.config import AppConfig
from archive_org.db import DatabaseManager
from archive_org.ui.app import create_app
from archive_org.vision.pipeline import OmniVisionAgent, _resolve_suggested_filename
from archive_org.vision.prep import PreparedFrame, PreparedMediaChunk
from archive_org.vision.schemas import OmniAssetTag


def _make_tag(**overrides) -> OmniAssetTag:
    base = {
        "category": "wildlife_mammal",
        "species_common": "Royal Bengal Tiger",
        "species_confidence": 0.95,
        "behavior": "walking_or_running",
        "lighting_mood": "golden_hour",
        "shot_framing": "medium_habitat",
        "aesthetic_score": 5,
        "reel_worthy": True,
        "visual_caption": "Tiger walking along forest trail.",
        "suggested_filename": "bengal_tiger_walking_trail",
    }
    base.update(overrides)
    return OmniAssetTag(**base)


def test_schema_requires_suggested_filename() -> None:
    """OmniAssetTag must reject missing or too-short suggested_filename."""
    with pytest.raises(ValidationError):
        OmniAssetTag(
            category="wildlife_mammal",
            species_common="Tiger",
            species_confidence=0.9,
            behavior="resting",
            lighting_mood="overcast",
            shot_framing="close_up",
            aesthetic_score=4,
            reel_worthy=False,
            visual_caption="Resting tiger.",
        )

    with pytest.raises(ValidationError):
        _make_tag(suggested_filename="")


def test_resolve_suggested_filename_fallback() -> None:
    """_resolve_suggested_filename falls back deterministically when value is generic."""
    tag = _make_tag(suggested_filename="none")
    assert _resolve_suggested_filename(tag, "VID_001.mp4") == "royal_bengal_tiger_walking_or_running"

    tag_unknown = _make_tag(
        suggested_filename="unknown",
        species_common="none",
        category="landscape",
        behavior="scenic_still",
    )
    assert _resolve_suggested_filename(tag_unknown, "DJI_0042.MP4") == "landscape_dji_0042"


def test_force_retag_and_skip_summary_and_canonical_backfill(tmp_path: Path) -> None:
    """tag_archive reports skip_summary on 0 pending, and force_retag re-tags duplicates & backfills canonical."""
    db_path = tmp_path / "phase15.db"
    db = DatabaseManager(db_path)
    db.init_db()

    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    d1.mkdir()
    d2.mkdir()
    (d1 / "orig.mp4").write_bytes(b"vid")
    (d2 / "copy.mp4").write_bytes(b"vid")

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES ('D1', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (str(d1),),
        )
        d1_id = cur.lastrowid
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES ('D2', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (str(d2),),
        )
        d2_id = cur.lastrowid

        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status, duration_sec, has_audio
            ) VALUES (?, 'orig.mp4', 'orig.mp4', '.mp4', 'video', 3, '2026-01-01T00:00:00Z', 'ingested', 'done', 5.0, 0)
            """,
            (d1_id,),
        )
        orig_id = cur.lastrowid

        # Canonical tag has blank suggested_filename
        cur.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, audio_events_json, speech_transcript,
                has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_mammal', 'Tiger', 0.9,
                      'walking_or_running', 'overcast', 'medium', 4, 1,
                      'Tiger', '', '[]', '', 0, '{}', '2026-01-01T00:00:00Z', '')
            """,
            (orig_id,),
        )

        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status, is_duplicate_of_asset_id, duration_sec, has_audio
            ) VALUES (?, 'copy.mp4', 'copy.mp4', '.mp4', 'video', 3, '2026-01-01T00:00:00Z', 'ingested', 'skipped_duplicate', ?, 5.0, 0)
            """,
            (d2_id, orig_id),
        )
        copy_id = cur.lastrowid

    cfg = AppConfig()
    agent = OmniVisionAgent(db, cfg)

    # 1. Normal run on D2 yields 0 pending and populates skip_summary
    prog_empty = agent.tag_archive(drive_label="D2")
    assert prog_empty.total == 0
    assert prog_empty.skip_summary.get("skipped_duplicate") == 1

    # 2. Force re-tag on D2 processes copy.mp4 and backfills canonical orig_id's blank suggested_filename
    fake_chunk = PreparedMediaChunk(
        frames=[PreparedFrame(timestamp_sec=1.0, image_bytes=b"img", b64_data="ZmFrZQ==")],
        has_audio=False,
        is_audio_silent=True,
        frame_timestamps=[1.0],
    )
    fake_tag = _make_tag(suggested_filename="bengal_tiger_forest_walk")

    with patch.object(agent.preprocessor, "prepare_video_chunks", return_value=[fake_chunk]):
        with patch("archive_org.vision.pipeline.OmniClient") as mock_client_cls:
            mock_client_cls.return_value.__enter__.return_value.generate_tags.return_value = (
                fake_tag,
                fake_tag.model_dump(),
                {"latency_ms": 120.0},
            )
            prog_force = agent.tag_archive(drive_label="D2", force_retag=True)

    assert prog_force.completed == 1
    with db.get_connection() as conn:
        copy_tag = conn.execute("SELECT suggested_filename FROM omni_tags WHERE asset_id = ?", (copy_id,)).fetchone()
        orig_tag = conn.execute("SELECT suggested_filename FROM omni_tags WHERE asset_id = ?", (orig_id,)).fetchone()
    assert copy_tag["suggested_filename"] == "bengal_tiger_forest_walk"
    assert orig_tag["suggested_filename"] == "bengal_tiger_forest_walk"


def test_workspace_files_duplicate_metadata_and_single_retag_endpoint(tmp_path: Path) -> None:
    """GET /api/workspace/files returns duplicate_of_* and POST /api/assets/{id}/retag works."""
    db_path = tmp_path / "ui15.db"
    db = DatabaseManager(db_path)
    db.init_db()

    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    d1.mkdir()
    d2.mkdir()

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES ('D1', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (str(d1.resolve()),),
        )
        d1_id = cur.lastrowid
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES ('D2', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (str(d2.resolve()),),
        )
        d2_id = cur.lastrowid

        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status
            ) VALUES (?, 'orig.mp4', 'orig.mp4', '.mp4', 'video', 100, '2026-01-01T00:00:00Z', 'ingested', 'done')
            """,
            (d1_id,),
        )
        orig_id = cur.lastrowid

        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status, is_duplicate_of_asset_id
            ) VALUES (?, 'video2.mp4', 'video2.mp4', '.mp4', 'video', 100, '2026-01-01T00:00:00Z', 'ingested', 'skipped_duplicate', ?)
            """,
            (d2_id, orig_id),
        )
        copy_id = cur.lastrowid

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    app = create_app(cfg)
    client = TestClient(app)

    res = client.get("/api/workspace/files", params={"folder_path": str(d2)})
    assert res.status_code == 200
    f0 = res.json()["files"][0]
    assert f0["tag_status"] == "skipped_duplicate"
    assert f0["duplicate_of_label"] == "D1"
    assert f0["duplicate_of_name"] == "orig.mp4"

    # Retag endpoint rejects when engine is unreachable
    with patch("archive_org.ui.engine.EngineManager.get_status", return_value={"reachable": False}):
        res_unreach = client.post(f"/api/assets/{copy_id}/retag", json={"include_audio": True})
    assert res_unreach.status_code == 400

    # Retag endpoint succeeds when engine is reachable and tag_single_asset returns result
    with patch("archive_org.ui.engine.EngineManager.get_status", return_value={"reachable": True}):
        with patch(
            "archive_org.vision.pipeline.OmniVisionAgent.tag_single_asset",
            return_value={
                "asset_id": copy_id,
                "tag_status": "done",
                "species_common": "Tiger",
                "new_file_name": "tiger_walking.mp4",
                "description": "Tiger walking",
            },
        ):
            res_ok = client.post(f"/api/assets/{copy_id}/retag", json={"include_audio": True})
    assert res_ok.status_code == 200
    assert res_ok.json()["new_file_name"] == "tiger_walking.mp4"
