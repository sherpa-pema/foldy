"""Targeted unit tests for Phase 1 video pipeline, context fallback, and error surfacing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from archive_org.config import AppConfig, OmniConfig
from archive_org.db import DatabaseManager
from archive_org.ui.app import create_app
from archive_org.vision.client import OmniClient
from archive_org.vision.pipeline import OmniVisionAgent
from archive_org.vision.prep import MediaPreprocessor, PreparedFrame, PreparedMediaChunk


def test_video_frame_extraction_fallback_to_frame_zero(tmp_path: Path) -> None:
    """When timestamped seeks fail, prepare_video_chunks falls back to -ss 0 frame-0 extraction."""
    cfg = OmniConfig(video_max_frames_short=3, video_max_image_edge_px=512)
    prep = MediaPreprocessor(cfg, tmp_root=tmp_path / "tmp_media")
    dummy_video = tmp_path / "clip.mp4"
    dummy_video.write_bytes(b"fake-video")

    def fake_run(cmd, check=True, capture_output=True, timeout=20):
        ss_idx = cmd.index("-ss") + 1
        ss_val = cmd[ss_idx]
        out_path = Path(cmd[-1])
        if ss_val != "0":
            raise subprocess.CalledProcessError(1, cmd, stderr=b"seek past EOF")
        # Fallback -ss 0 succeeds and writes a valid JPEG
        Image.new("RGB", (64, 64), color=(10, 20, 30)).save(out_path, format="JPEG")
        return subprocess.CompletedProcess(cmd, 0)

    with patch("archive_org.vision.prep.subprocess.run", side_effect=fake_run):
        chunks = prep.prepare_video_chunks(dummy_video, duration_sec=5.0, has_audio=False)

    assert len(chunks) == 1
    assert len(chunks[0].frames) == 1
    assert chunks[0].frames[0].timestamp_sec == 0.0


def test_pipeline_rejects_empty_frames_and_notifies_progress(tmp_path: Path) -> None:
    """tag_archive must reject chunks with frames=[] and still invoke progress_callback on error."""
    db_path = tmp_path / "test.db"
    db = DatabaseManager(db_path)
    db.init_db()

    drive_root = tmp_path / "drive"
    drive_root.mkdir()
    vid = drive_root / "broken.mp4"
    vid.write_bytes(b"broken")

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            ("TEST_DRIVE", str(drive_root)),
        )
        drive_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status, duration_sec, has_audio
            ) VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z', 'ingested', 'pending', 5.0, 0)
            """,
            (drive_id, "broken.mp4", "broken.mp4", ".mp4", "video", 6),
        )
        asset_id = cur.lastrowid

    app_cfg = AppConfig()
    agent = OmniVisionAgent(db, app_cfg)
    empty_chunk = PreparedMediaChunk(frames=[], has_audio=False, is_audio_silent=True)
    callbacks = []

    with patch.object(agent.preprocessor, "prepare_video_chunks", return_value=[empty_chunk]):
        with patch("archive_org.vision.pipeline.OmniClient") as mock_client_cls:
            progress = agent.tag_archive(
                drive_label="TEST_DRIVE",
                progress_callback=lambda p: callbacks.append(p.errors),
            )

    assert progress.errors == 1
    assert callbacks == [1]
    mock_client_cls.return_value.__enter__.return_value.generate_tags.assert_not_called()

    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT omni_tag_status, error_message FROM assets WHERE id = ?", (asset_id,)
        ).fetchone()
    assert row["omni_tag_status"] == "error"
    assert "No valid frames extracted" in row["error_message"]


def test_omni_client_audio_strip_then_middle_frame_fallback() -> None:
    """OmniClient strips audio on HTTP 400, then retries with middle frame only if 400 persists."""
    cfg = OmniConfig(server_url="http://127.0.0.1:4212/v1")
    client = OmniClient(cfg)

    valid_tag_json = json.dumps(
        {
            "category": "wildlife_mammal",
            "species_common": "Snow Leopard",
            "species_confidence": 0.9,
            "behavior": "walking_or_running",
            "lighting_mood": "overcast",
            "shot_framing": "wide_establishing",
            "aesthetic_score": 5,
            "reel_worthy": True,
            "visual_caption": "Snow leopard walking on ridge.",
            "audio_summary": "wind",
            "audio_events": ["wind"],
            "speech_transcript": "",
            "has_useful_ambient_audio": False,
            "suggested_filename": "snow_leopard_ridge",
        }
    )

    req = httpx.Request("POST", "http://127.0.0.1:4212/v1/chat/completions")
    err_400 = httpx.Response(400, text="context size exceeded", request=req)
    ok_200 = httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": valid_tag_json}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
        },
        request=req,
    )

    frames = [
        PreparedFrame(timestamp_sec=1.0, image_bytes=b"1", b64_data="ZmFrZTE="),
        PreparedFrame(timestamp_sec=2.0, image_bytes=b"2", b64_data="ZmFrZTI="),
        PreparedFrame(timestamp_sec=3.0, image_bytes=b"3", b64_data="ZmFrZTM="),
    ]

    with patch.object(client.client, "post", side_effect=[err_400, err_400, ok_200]) as mock_post:
        tag, _, _ = client.generate_tags(
            system_prompt="sys",
            user_prompt="usr",
            frames=frames,
            audio_b64="YXVkaW8=",
            retries=0,
        )

    assert tag.species_common == "Snow Leopard"
    assert mock_post.call_count == 3
    # Final call should only contain 1 image_url (the middle frame)
    final_content = mock_post.call_args_list[2].kwargs["json"]["messages"][1]["content"]
    image_items = [c for c in final_content if c.get("type") == "image_url"]
    assert len(image_items) == 1
    assert image_items[0]["image_url"]["url"].endswith("ZmFrZTI=")
    client.close()


def test_workspace_files_returns_error_message(tmp_path: Path) -> None:
    """GET /api/workspace/files must include error_message for errored assets."""
    db_path = tmp_path / "ui_test.db"
    db = DatabaseManager(db_path)
    db.init_db()

    folder = tmp_path / "media"
    folder.mkdir()

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            ("UI_DRIVE", str(folder.resolve())),
        )
        drive_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc,
                ingest_status, omni_tag_status, error_message
            ) VALUES (?, ?, ?, ?, ?, ?, '2026-01-01T00:00:00Z', 'ingested', 'error', ?)
            """,
            (drive_id, "bad.mp4", "bad.mp4", ".mp4", "video", 1234, "ffmpeg failed: invalid data"),
        )

    app_cfg = AppConfig()
    app_cfg.database.path = str(db_path)
    app = create_app(app_cfg)
    test_client = TestClient(app)

    res = test_client.get("/api/workspace/files", params={"folder_path": str(folder)})
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    assert data["files"][0]["tag_status"] == "error"
    assert data["files"][0]["error_message"] == "ffmpeg failed: invalid data"
