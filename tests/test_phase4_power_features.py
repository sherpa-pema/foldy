"""Phase 4 tests: multi-chunk video merging, species glossary prompt, XMP/CSV export, and quarantine/rollback."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from archive_org.config import AppConfig
from archive_org.db import DatabaseManager
from archive_org.export.exporters import export_xmp_sidecars
from archive_org.ui.app import create_app
from archive_org.vision.pipeline import OmniVisionAgent
from archive_org.vision.prep import PreparedFrame, PreparedMediaChunk
from archive_org.vision.prompts import build_system_prompt
from archive_org.vision.schemas import OmniAssetTag, VideoHighlight


def _seed_drive(db: DatabaseManager, root: Path, label: str = "P4_DRIVE") -> int:
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (label, str(root.resolve())),
        )
        return cur.lastrowid


def test_species_glossary_and_location_hints_in_prompt() -> None:
    """build_system_prompt injects species_glossary and location_hints cleanly."""
    prompt = build_system_prompt(
        has_audio=True,
        species_glossary=["Snow Leopard", "Red Panda"],
        location_hints=["Bardiya National Park", "Sagarmatha"],
    )
    assert "Snow Leopard, Red Panda" in prompt
    assert "Bardiya National Park, Sagarmatha" in prompt
    assert "audio track is attached" in prompt.lower()


def test_multi_chunk_video_merging(tmp_path: Path) -> None:
    """OmniVisionAgent analyzes all chunks, offsets chunk-relative highlights, and picks best species."""
    db_path = tmp_path / "mc.db"
    db = DatabaseManager(db_path)
    db.init_db()
    agent = OmniVisionAgent(db, AppConfig())

    ch1 = PreparedMediaChunk(
        frames=[PreparedFrame(timestamp_sec=10.0, image_bytes=b"1", b64_data="MQ==")],
        has_audio=True,
        is_audio_silent=False,
        start_sec=0.0,
        end_sec=60.0,
        duration_sec=60.0,
        frame_timestamps=[10.0],
    )
    ch2 = PreparedMediaChunk(
        frames=[PreparedFrame(timestamp_sec=75.0, image_bytes=b"2", b64_data="Mg==")],
        has_audio=True,
        is_audio_silent=False,
        start_sec=60.0,
        end_sec=120.0,
        duration_sec=60.0,
        frame_timestamps=[75.0],
    )

    tag1 = OmniAssetTag(
        category="landscape",
        species_common="none",
        species_confidence=0.2,
        behavior="scenic_still",
        lighting_mood="overcast",
        shot_framing="wide_establishing",
        aesthetic_score=3,
        reel_worthy=False,
        visual_caption="Misty ridge.",
        suggested_filename="misty_ridge_scene",
        audio_summary="Wind blowing",
        audio_events=["wind"],
        highlights=[
            VideoHighlight(start_sec=5.0, end_sec=10.0, action_summary="Pan across ridge", audio_note="Wind", highlight_score=6.0)
        ],
    )
    tag2 = OmniAssetTag(
        category="wildlife_mammal",
        species_common="Snow Leopard",
        species_confidence=0.92,
        behavior="walking_or_running",
        lighting_mood="golden_hour",
        shot_framing="medium_habitat",
        aesthetic_score=5,
        reel_worthy=True,
        visual_caption="Snow leopard stalking across rocky ledge.",
        suggested_filename="snow_leopard_stalking_ledge",
        audio_summary="Gravel crunch",
        audio_events=["wind", "gravel_footsteps"],
        highlights=[
            VideoHighlight(start_sec=12.0, end_sec=18.0, action_summary="Leopard leaps", audio_note="Gravel", highlight_score=9.5)
        ],
    )

    mock_client = MagicMock()
    mock_client.generate_tags.side_effect = [
        (tag1, tag1.model_dump(), {"latency_ms": 100.0}),
        (tag2, tag2.model_dump(), {"latency_ms": 150.0}),
    ]

    merged, _, metrics = agent._analyze_chunks(
        client=mock_client,
        item={"file_name": "long_clip.mp4", "media_type": "video"},
        chunks=[ch1, ch2],
        no_audio=False,
    )

    assert mock_client.generate_tags.call_count == 2
    assert merged.species_common == "Snow Leopard"
    assert merged.aesthetic_score == 5
    assert merged.reel_worthy is True
    assert merged.suggested_filename == "snow_leopard_stalking_ledge"
    assert len(merged.highlights) == 2
    assert merged.highlights[0].start_sec == 5.0
    assert merged.highlights[1].start_sec == 72.0  # 12.0 + 60.0 offset
    assert merged.highlights[1].end_sec == 78.0
    assert merged.audio_events == ["wind", "gravel_footsteps"]
    assert metrics["latency_ms"] == 250.0


def test_export_xmp_sidecars_and_highlights_csv(tmp_path: Path) -> None:
    """export_xmp_sidecars writes .xmp without altering media, and /api/export/highlights.csv returns CSV."""
    db_path = tmp_path / "exp.db"
    db = DatabaseManager(db_path)
    db.init_db()
    folder = tmp_path / "media"
    folder.mkdir()
    photo = folder / "monal.jpg"
    photo.write_bytes(b"original-jpeg-bytes")

    drive_id = _seed_drive(db, folder, label="EXP_DRIVE")
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status) "
            "VALUES (?, 'monal.jpg', 'monal.jpg', '.jpg', 'photo', 19, '2026-01-01T00:00:00Z', 'ingested', 'done')",
            (drive_id,),
        )
        p_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, audio_events_json, speech_transcript,
                has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_bird', 'Himalayan Monal', 0.95,
                      'perched', 'golden_hour', 'tight_closeup', 5, 1,
                      'Male monal perched on pine branch.', '', '[]', '', 0, '{}', '2026-01-01T00:00:00Z', 'himalayan_monal_perched')
            """,
            (p_id,),
        )

        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status) "
            "VALUES (?, 'tiger.mp4', 'tiger.mp4', '.mp4', 'video', 100, '2026-01-01T00:00:00Z', 'ingested', 'done')",
            (drive_id,),
        )
        v_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, audio_events_json, speech_transcript,
                has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_mammal', 'Bengal Tiger', 0.98,
                      'walking_or_running', 'golden_hour', 'medium_habitat', 5, 1,
                      'Tiger crossing forest road.', '', '[]', '', 0, '{}', '2026-01-01T00:00:00Z', 'bengal_tiger_crossing')
            """,
            (v_id,),
        )
        cur.execute(
            "INSERT INTO video_segments (asset_id, start_sec, end_sec, action_summary, audio_note, highlight_score) "
            "VALUES (?, 2.5, 8.0, 'Tiger walks into clearing', 'Alarm call', 9.2)",
            (v_id,),
        )

    res = export_xmp_sidecars(db, drive_id=drive_id)
    assert res["written"] == 1
    xmp_file = folder / "monal.xmp"
    assert xmp_file.is_file()
    xmp_text = xmp_file.read_text(encoding="utf-8")
    assert "<xmp:Rating>5</xmp:Rating>" in xmp_text
    assert "Himalayan Monal" in xmp_text
    assert photo.read_bytes() == b"original-jpeg-bytes"

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))
    r_csv = client.get("/api/export/highlights.csv", params={"drive_label": "EXP_DRIVE"})
    assert r_csv.status_code == 200
    rows = list(csv.reader(io.StringIO(r_csv.text)))
    assert len(rows) == 2
    assert rows[1][1] == "tiger.mp4"
    assert rows[1][3] == "Bengal Tiger"
    assert rows[1][10] == "Tiger walks into clearing"


def test_quarantine_duplicates_and_rollback(tmp_path: Path) -> None:
    """POST /api/cleanup/quarantine moves duplicates to _Foldy_Quarantine/ and rollback restores them."""
    db_path = tmp_path / "quar.db"
    db = DatabaseManager(db_path)
    db.init_db()
    drive_dir = tmp_path / "drive"
    sub = drive_dir / "day1"
    sub.mkdir(parents=True)
    orig = sub / "orig.jpg"
    dup = sub / "dup.jpg"
    orig.write_bytes(b"same")
    dup.write_bytes(b"same")

    drive_id = _seed_drive(db, drive_dir, label="Q_DRIVE")
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status) "
            "VALUES (?, 'day1/orig.jpg', 'orig.jpg', '.jpg', 'photo', 4, '2026-01-01T00:00:00Z', 'ingested', 'done')",
            (drive_id,),
        )
        orig_id = cur.lastrowid
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status, is_duplicate_of_asset_id) "
            "VALUES (?, 'day1/dup.jpg', 'dup.jpg', '.jpg', 'photo', 4, '2026-01-01T00:00:00Z', 'ingested', 'skipped_duplicate', ?)",
            (drive_id, orig_id),
        )

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))

    r_cand = client.get("/api/cleanup/candidates", params={"drive_id": drive_id})
    assert r_cand.status_code == 200
    assert len(r_cand.json()["duplicates"]) == 1
    assert r_cand.json()["duplicate_bytes"] == 4

    r_q = client.post("/api/cleanup/quarantine", json={"drive_id": drive_id, "target_type": "duplicates"})
    assert r_q.status_code == 200
    q_data = r_q.json()
    assert q_data["success"] is True
    assert q_data["success_count"] == 1
    assert not dup.exists()
    assert (drive_dir / "_Foldy_Quarantine" / "duplicates" / "day1" / "dup.jpg").is_file()
    assert orig.is_file()

    # Rollback restores dup.jpg
    r_rb = client.post("/api/organize/rollback", json={"run_id": q_data["run_id"]})
    assert r_rb.status_code == 200
    assert r_rb.json()["restored_count"] == 1
    assert dup.is_file()
