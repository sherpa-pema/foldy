"""Unit and integration tests for Phase 3: Local Studio UI & REST API."""

from __future__ import annotations

import os
from pathlib import Path
import time
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from archive_org.config import AppConfig, OmniConfig, DatabaseConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ui.app import create_app
from archive_org.ui.engine import EngineManager
from archive_org.ui.jobs import JobManager
from archive_org.ui.media import MediaManager


@pytest.fixture
def test_app_and_client(tmp_path: Path):
    """Create a scoped test FastAPI app with temporary SQLite database and cache."""
    db_path = tmp_path / "test_chungba.db"
    cache_dir = tmp_path / "cache"
    tmp_media_dir = tmp_path / "tmp_media"
    thumb_dir = tmp_path / "thumb_cache"
    thumb_dir.mkdir(parents=True, exist_ok=True)

    config = AppConfig(
        database=DatabaseConfig(
            path=str(db_path),
            cache_dir=str(cache_dir),
            tmp_media_dir=str(tmp_media_dir),
            batch_commit_size=10,
        ),
        omni=OmniConfig(
            model_dir=str(tmp_path / "models"),
            server_url="http://127.0.0.1:4212/v1",
        ),
    )

    app = create_app(config)
    # Monkey patch thumb_dir on media_manager if needed
    client = TestClient(app)
    return app, client, config


def test_index_and_static_files(test_app_and_client):
    _, client, _ = test_app_and_client
    res = client.get("/")
    assert res.status_code == 200
    assert "Chungba Wildlife Archive" in res.text
    assert "Workspace" in res.text

    css_res = client.get("/static/styles.css")
    assert css_res.status_code == 200
    assert "--bg-canvas" in css_res.text

    js_res = client.get("/static/app.js")
    assert js_res.status_code == 200
    assert "fetchEngineStatus" in js_res.text


def test_system_health_endpoint(test_app_and_client):
    _, client, _ = test_app_and_client
    res = client.get("/api/system/health")
    assert res.status_code == 200
    data = res.json()
    assert "dependencies" in data
    assert "kpis" in data
    assert isinstance(data["dependencies"], list)
    assert any(d["name"] == "Python" for d in data["dependencies"])
    assert any(d["name"] == "SQLite FTS5" for d in data["dependencies"])
    assert "total_assets" in data["kpis"]


def test_engine_manager_lifecycle(tmp_path: Path):
    model_dir = tmp_path / "models"
    model_dir.mkdir(parents=True, exist_ok=True)
    m_file = model_dir / "LFM3-Omni-2B-F16.gguf"
    p_file = model_dir / "mmproj-LFM3-Omni-2B-F16.gguf"
    m_file.write_bytes(b"GGUF_MODEL")
    p_file.write_bytes(b"GGUF_PROJ")

    cfg = AppConfig(
        omni=OmniConfig(
            model_dir=str(model_dir),
            server_url="http://127.0.0.1:49999/v1",
        )
    )
    mgr = EngineManager(cfg)

    # Status when stopped
    with patch("archive_org.ui.engine.check_server_health", return_value=(False, "Stopped")):
        status = mgr.get_status()
    assert status["reachable"] is False
    assert status["managed_by_ui"] is False
    assert status["model_file"] == "LFM3-Omni-2B-F16.gguf"
    assert status["mmproj_file"] == "mmproj-LFM3-Omni-2B-F16.gguf"

    # Mock starting process
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    mock_proc.stdout = None

    with patch("subprocess.Popen", return_value=mock_proc):
        with patch("archive_org.ui.engine.check_server_health", return_value=(True, "OK")):
            res = mgr.start()
            assert res["success"] is True

    # Stop process
    stop_res = mgr.stop()
    assert stop_res["success"] is True
    assert mgr.is_managed_running() is False


def test_engine_manager_stops_external_process(tmp_path: Path):
    """stop() must also terminate orphaned/external llama-server processes when self.process is None."""
    import sys

    cfg = AppConfig(omni=OmniConfig(server_url="http://127.0.0.1:49999/v1"))
    mgr = EngineManager(cfg)
    assert mgr.process is None

    with patch("archive_org.ui.engine.check_server_health", return_value=(True, "OK")):
        with patch.object(mgr, "_find_external_llama_server_pids", return_value=[98765]):
            with patch("subprocess.run") as mock_run:
                res = mgr.stop()

    assert res["success"] is True
    assert "stopped successfully" in res["message"].lower()
    if sys.platform == "win32":
        mock_run.assert_called_once_with(
            ["taskkill", "/F", "/T", "/PID", "98765"],
            capture_output=True,
            check=False,
        )


def test_scan_job_and_assets_api(test_app_and_client, synthetic_drive: Path):
    app, client, config = test_app_and_client

    # Verify source file mtime beforehand
    sample_file = next(synthetic_drive.rglob("*.jpg"))
    mtime_before = sample_file.stat().st_mtime
    size_before = sample_file.stat().st_size

    # 1. Trigger background scan job via API
    res = client.post(
        "/api/jobs/scan",
        json={
            "folder_path": str(synthetic_drive),
            "drive_label": "TEST_DRIVE",
            "limit": 25,
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True
    assert "job_id" in data

    # Wait briefly for background thread to complete
    time.sleep(1.5)

    # 2. Check current job status
    curr_res = client.get("/api/jobs/current")
    assert curr_res.status_code == 200
    job_info = curr_res.json().get("job")
    assert job_info is not None
    assert job_info["type"] == "scan"
    assert job_info["status"] in ("completed", "running")

    # 3. Verify STRICT READ-ONLY RULE: source files are 100% unmodified
    assert sample_file.stat().st_mtime == mtime_before
    assert sample_file.stat().st_size == size_before

    # 4. Check /api/drives
    drives_res = client.get("/api/drives")
    assert drives_res.status_code == 200
    d_data = drives_res.json()
    assert len(d_data["drives"]) >= 1
    drv = d_data["drives"][0]
    assert drv["label"] == "TEST_DRIVE"
    assert drv["total_assets"] > 0

    # 5. Check /api/assets
    assets_res = client.get("/api/assets?page=1&page_size=20")
    assert assets_res.status_code == 200
    a_data = assets_res.json()
    assert a_data["total"] > 0
    assert len(a_data["items"]) > 0

    first_asset = a_data["items"][0]
    asset_id = first_asset["id"]

    # 6. Check /api/assets/{id}
    detail_res = client.get(f"/api/assets/{asset_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["id"] == asset_id
    assert "effective_tags" in detail
    assert "burst_siblings" in detail

    # 7. Check /api/media/{id}/thumb generates cached 480px thumbnail
    thumb_res = client.get(f"/api/media/{asset_id}/thumb")
    assert thumb_res.status_code == 200
    assert thumb_res.headers["content-type"].startswith("image/")

    # Check cached file
    cached_thumb = Path("data/thumb_cache") / f"{asset_id}.jpg"
    if cached_thumb.exists():
        assert cached_thumb.stat().st_size > 0
        with Image.open(cached_thumb) as img:
            assert max(img.size) <= 480

    # 8. Check /api/media/{id}/preview
    prev_res = client.get(f"/api/media/{asset_id}/preview")
    assert prev_res.status_code == 200
    assert prev_res.headers["content-type"].startswith("image/")

    # 9. Find video asset to test /api/media/{id}/video
    videos = [i for i in a_data["items"] if i["media_type"] == "video"]
    if videos:
        vid_id = videos[0]["id"]
        vid_res = client.get(f"/api/media/{vid_id}/video")
        assert vid_res.status_code == 200
        assert vid_res.headers.get("accept-ranges") == "bytes"

    # 10. Check /api/media/{id}/reveal (mocking subprocess)
    with patch("subprocess.Popen") as mock_open:
        rev_res = client.post(f"/api/media/{asset_id}/reveal")
        assert rev_res.status_code == 200
        assert rev_res.json()["success"] is True
        assert mock_open.called


def test_pick_folder_api(test_app_and_client):
    app, client, config = test_app_and_client

    with patch("subprocess.run") as mock_sub:
        mock_sub.return_value = MagicMock(returncode=0, stdout='{"path": "C:\\\\MockWildlifeFolder"}')
        res = client.post("/api/system/pick-folder")
        assert res.status_code == 200
        data = res.json()
        assert data["path"] == "C:\\MockWildlifeFolder"
        assert data["suggested_drive_label"] is not None


def test_engine_api_routes(test_app_and_client):
    app, client, config = test_app_and_client

    # GET /api/engine/status
    res = client.get("/api/engine/status")
    assert res.status_code == 200
    assert "reachable" in res.json()

    # POST /api/engine/start (mocked)
    with patch("archive_org.ui.engine.EngineManager.start", return_value={"success": True, "message": "mocked"}):
        start_res = client.post("/api/engine/start")
        assert start_res.status_code == 200
        assert start_res.json()["success"] is True

    # POST /api/engine/stop (mocked)
    with patch("archive_org.ui.engine.EngineManager.stop", return_value={"success": True, "message": "stopped"}):
        stop_res = client.post("/api/engine/stop")
        assert stop_res.status_code == 200
        assert stop_res.json()["success"] is True


def test_job_tag_api(test_app_and_client):
    app, client, config = test_app_and_client

    # Trigger tag job (mocked agent)
    with patch("archive_org.ui.jobs.OmniVisionAgent.tag_archive"):
        res = client.post(
            "/api/jobs/tag",
            json={
                "drive_label": "TEST",
                "media_type": "all",
                "limit": 5,
                "include_audio": True,
                "retry_errors": False,
            },
        )
        assert res.status_code == 200
        assert res.json()["success"] is True


def test_job_stop_cooperative(test_app_and_client):
    app, client, config = test_app_and_client

    # No job running yet
    stop_res = client.post("/api/jobs/stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["success"] is False

    # Start dummy job and test stop
    db_mgr = DatabaseManager(config.database.path)
    job_mgr = JobManager(db_mgr, config)

    # Manually start scan job with tiny limit
    ok, msg, jid = job_mgr.start_scan_job(
        folder_path=str(Path.cwd()),
        drive_label="DUMMY",
        limit=1,
    )
    assert ok is True

    # Stop job
    stop_ok, stop_msg = job_mgr.stop_current_job()
    assert stop_ok is True


def test_folder_picker_and_resolve_path_api(test_app_and_client, tmp_path):
    _, client, _ = test_app_and_client

    # Test resolve-path with non-existent directory
    res_bad = client.post("/api/system/resolve-path", json={"path": "Z:\\non_existent_dir_12345"})
    assert res_bad.status_code == 200
    assert res_bad.json()["valid"] is False

    # Test resolve-path with existing directory
    res_good = client.post("/api/system/resolve-path", json={"path": str(tmp_path)})
    assert res_good.status_code == 200
    assert res_good.json()["valid"] is True
    assert res_good.json()["path"] == str(tmp_path.resolve())
    assert "suggested_drive_label" in res_good.json()

    # Test pick-folder endpoint (mocking picker subprocess)
    with patch("subprocess.run") as mock_sub:
        import json as _json
        mock_sub.return_value = MagicMock(
            returncode=0,
            stdout=_json.dumps({"path": str(tmp_path)}),
            stderr="",
        )
        pick_res = client.post("/api/system/pick-folder", json={"initial_path": str(tmp_path)})
        assert pick_res.status_code == 200
        data = pick_res.json()
        assert data["path"] == str(tmp_path.resolve())
        assert data["cancelled"] is False


def test_available_drives_api(test_app_and_client):
    _, client, _ = test_app_and_client
    res = client.get("/api/system/available-drives")
    assert res.status_code == 200
    data = res.json()
    assert "drives" in data
    assert isinstance(data["drives"], list)


def test_workspace_files_api(test_app_and_client):
    app, client, config = test_app_and_client
    db_mgr = app.state.db_manager

    # 1. Insert drive & asset
    with db_mgr.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) VALUES ('TEST_WORKSPACE_DRIVE', 'C:/TestWorkspace', '2024-10-15T09:00:00Z', '2024-10-15T09:00:00Z')"
        )
        d_id = cur.lastrowid
        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type, file_size,
                mtime_utc, file_created_at_utc, width, height, camera_make,
                camera_model, lens_model, focal_length_mm, iso, aperture, ingest_status
            ) VALUES (
                ?, 'Nepal/IMG_001.JPG', 'IMG_001.JPG', '.jpg', 'photo', 5242880,
                '2024-10-15T10:00:00Z', '2024-10-15T09:30:00Z', 6000, 4000, 'Sony',
                'ILCE-7RM5', 'FE 200-600mm F5.6-6.3 G OSS', 400.0, 800, 6.3, 'ingested'
            )
            """,
            (d_id,),
        )
        a_id = cur.lastrowid

    # 2. Query workspace files before tagging
    res = client.get("/api/workspace/files", params={"drive_label": "TEST_WORKSPACE_DRIVE"})
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 1
    file_item = data["files"][0]
    assert file_item["file_name"] == "IMG_001.JPG"
    assert file_item["file_size"] == 5242880
    assert file_item["file_size_formatted"] == "5.0 MB"
    assert "2024-10-15" in file_item["date_created_formatted"]
    assert "6000x4000" in file_item["metadata"]["summary"]
    assert "ILCE-7RM5" in file_item["exif"]["summary"]
    # New File Name and Description should be blank before LLM analysis
    assert file_item["new_file_name"] == ""
    assert file_item["description"] == ""

    # 3. Insert simulated LLM omni tag
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, suggested_filename, tagged_at
            ) VALUES (
                ?, 'Liquid-LFM3-Omni-2B', 'wildlife_mammal', 'Snow Leopard', 0.98,
                'walking_or_running', 'misty_dawn', 'medium_habitat', 5, 1,
                'A snow leopard stalking along a rocky Himalayan ridge.', '',
                'snow_leopard_stalking_ridge', '2024-10-15T10:05:00Z'
            )
            """,
            (a_id,),
        )

    # 4. Query workspace files after tagging: New File Name and Description populated
    res_after = client.get("/api/workspace/files", params={"drive_label": "TEST_WORKSPACE_DRIVE"})
    assert res_after.status_code == 200
    data_after = res_after.json()
    item_after = data_after["files"][0]
    assert item_after["new_file_name"] == "snow_leopard_stalking_ridge.jpg"
    assert item_after["description"] == "A snow leopard stalking along a rocky Himalayan ridge."

