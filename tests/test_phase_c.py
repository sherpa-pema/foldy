import pytest
from pathlib import Path
from fastapi.testclient import TestClient

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ui.media import MediaManager, PLACEHOLDER_SVG
from archive_org.ui.engine import EngineManager
from archive_org.ui.app import create_app


def test_path_traversal_containment(tmp_path: Path):
    db_file = tmp_path / "test_traversal.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    config = AppConfig()
    config.database.path = str(db_file)
    media_mgr = MediaManager(db_mgr, config)

    # Set up simulated drive mount directory
    mount_dir = tmp_path / "mock_drive"
    mount_dir.mkdir()
    valid_file = mount_dir / "folder" / "photo.jpg"
    valid_file.parent.mkdir(parents=True, exist_ok=True)
    valid_file.write_bytes(b"\xFF\xD8\xFF\xE0" + b"\x00" * 50)

    # Secret file outside mount directory
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()
    secret_file = secret_dir / "secret.txt"
    secret_file.write_text("SUPER_SECRET_DATA")

    now = "2026-11-22T10:00:00Z"
    with db_mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'Drive1', 'SER1', ?, ?, ?)",
            (str(mount_dir), now, now),
        )

        # Asset 1: Valid relative path
        conn.execute(
            """
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status)
            VALUES (1, 1, 'folder/photo.jpg', 'photo.jpg', '.jpg', 54, ?, 'photo', 'ingested')
            """,
            (now,),
        )

        # Asset 2: Malicious path traversal attempting to escape mount_dir
        conn.execute(
            """
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status)
            VALUES (2, 1, '../../secret/secret.txt', 'secret.txt', '.txt', 17, ?, 'photo', 'ingested')
            """,
            (now,),
        )

        # Asset 3: Absolute path injection in rel_path
        conn.execute(
            """
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status)
            VALUES (3, 1, '/etc/passwd', 'passwd', '', 100, ?, 'photo', 'ingested')
            """,
            (now,),
        )

    # 1. Valid path must resolve correctly
    resolved_path, mtype = media_mgr.resolve_asset_abs_path(1)
    assert resolved_path is not None
    assert resolved_path.resolve() == valid_file.resolve()
    assert mtype == "photo"

    # 2. Path traversal attack must be caught and blocked (returns None)
    resolved_path2, _ = media_mgr.resolve_asset_abs_path(2)
    assert resolved_path2 is None

    # 3. Absolute path injection must be sanitized and contained (or return None if non-existent inside mount)
    resolved_path3, _ = media_mgr.resolve_asset_abs_path(3)
    if resolved_path3 is not None:
        # If it resolves, it MUST be inside mount_dir
        assert resolved_path3.is_relative_to(mount_dir.resolve())


def test_engine_logs_ring_buffer():
    config = AppConfig()
    engine_mgr = EngineManager(config)

    # Populate 600 log lines to verify ring buffer caps at 500
    for i in range(600):
        engine_mgr.logs.append(f"Line {i}")

    assert len(engine_mgr.logs) == 500
    assert engine_mgr.logs[0] == "Line 100"
    assert engine_mgr.logs[-1] == "Line 599"

    # Test get_logs with tail
    tail_10 = engine_mgr.get_logs(tail=10)
    assert len(tail_10) == 10
    assert tail_10[-1] == "Line 599"
    assert tail_10[0] == "Line 590"

    tail_all = engine_mgr.get_logs(tail=1000)
    assert len(tail_all) == 500


def test_api_engine_logs_and_offline_drive(tmp_path: Path):
    db_file = tmp_path / "test_api_c.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    config = AppConfig()
    config.database.path = str(db_file)
    config.database.cache_dir = str(tmp_path / "cache")

    now = "2026-11-22T10:00:00Z"
    with db_mgr.session() as conn:
        # Drive with non-existent mount point (offline)
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'OfflineDrive', 'SER_OFF', 'Z:\\NonExistentDrive', ?, ?)",
            (now, now),
        )
        conn.execute(
            """
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status)
            VALUES (9001, 1, 'video.mp4', 'video.mp4', '.mp4', 1000, ?, 'video', 'ingested')
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status)
            VALUES (9002, 1, 'photo.jpg', 'photo.jpg', '.jpg', 1000, ?, 'photo', 'ingested')
            """,
            (now,),
        )

    app = create_app(config)
    client = TestClient(app)

    # 1. Test /api/engine/logs
    res = client.get("/api/engine/logs?tail=50")
    assert res.status_code == 200
    data = res.json()
    assert "logs" in data
    assert "total_buffered" in data
    assert data["tail"] == 50

    # 2. Test /api/media/{id}/thumb on offline drive returns SVG placeholder
    res_thumb = client.get("/api/media/9002/thumb")
    assert res_thumb.status_code == 200
    assert "image/svg+xml" in res_thumb.headers["content-type"]
    assert "Preview Unavailable" in res_thumb.text

    # 3. Test /api/media/{id}/preview on offline drive returns SVG placeholder
    res_prev = client.get("/api/media/9002/preview")
    assert res_prev.status_code == 200
    assert "image/svg+xml" in res_prev.headers["content-type"]
    assert "Preview Unavailable" in res_prev.text

    # 4. Test /api/media/{id}/video on offline drive returns 404
    res_vid = client.get("/api/media/9001/video")
    assert res_vid.status_code == 404
    assert "not accessible on disk" in res_vid.json()["detail"]

    # 5. Test /api/media/{id}/reveal on offline drive returns 400
    res_rev = client.post("/api/media/9001/reveal")
    assert res_rev.status_code == 400
    assert "not accessible on disk" in res_rev.json()["detail"]
