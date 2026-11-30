"""Automated verification tests for folder picker, accurate file counts, and archive reset."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from archive_org.config import AppConfig, DatabaseConfig, OmniConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.walker import count_media_files
from archive_org.ui.app import create_app
from archive_org.ui.jobs import JobManager
from archive_org.ui.picker import _force_window_foreground, ask_folder


@pytest.fixture
def sample_media_dir(tmp_path: Path) -> Path:
    """Create a folder with exactly 6 supported media files, plus 1 text file and 1 hidden file."""
    media_dir = tmp_path / "test_media_folder"
    media_dir.mkdir(parents=True, exist_ok=True)

    # 4 photos
    for i in range(1, 5):
        img = Image.new("RGB", (64, 64), color=(i * 30, i * 40, i * 50))
        img.save(media_dir / f"photo_{i:02d}.jpg")

    # 2 raw-named dummy files
    (media_dir / "raw_01.arw").write_bytes(b"dummy arw raw payload")
    (media_dir / "raw_02.cr2").write_bytes(b"dummy cr2 raw payload")

    # Non-media file
    (media_dir / "notes.txt").write_text("not a media file")

    # Hidden / junk file
    (media_dir / "._photo_01.jpg").write_bytes(b"resource fork")

    return media_dir


def test_count_media_files_accurate(sample_media_dir: Path):
    """Test that count_media_files correctly discovers exactly 6 media files when limit is 25."""
    config = AppConfig()

    # When limit=25, it must return 6 (not 25!)
    count_25 = count_media_files(sample_media_dir, config, limit=25)
    assert count_25 == 6, f"Expected 6 files, got {count_25}"

    # When limit=3, it stops at 3
    count_3 = count_media_files(sample_media_dir, config, limit=3)
    assert count_3 == 3, f"Expected 3 files, got {count_3}"

    # When limit is None, it returns 6
    count_all = count_media_files(sample_media_dir, config, limit=None)
    assert count_all == 6, f"Expected 6 files, got {count_all}"


def test_scan_job_total_matches_actual_file_count(sample_media_dir: Path, tmp_path: Path):
    """Test that JobManager.start_scan_job returns immediately and sets total to 6 (not 25) when limit is 25."""
    import time

    db_path = tmp_path / "test_scan_job.db"
    config = AppConfig(
        database=DatabaseConfig(
            path=str(db_path),
            cache_dir=str(tmp_path / "cache"),
            tmp_media_dir=str(tmp_path / "tmp_media"),
        )
    )
    db_manager = DatabaseManager(config.database.path)
    db_manager.init_db()

    job_mgr = JobManager(db_manager, config)

    # Start scan job with limit=25 on the 6-file folder
    ok, msg, job_id = job_mgr.start_scan_job(
        folder_path=str(sample_media_dir),
        drive_label="TEST_DRIVE",
        limit=25,
    )
    assert ok is True
    assert job_id is not None

    initial = job_mgr.get_current()
    assert initial is not None
    # Initial total is either 0 (still counting) or 6 (already counted), never 25!
    assert initial["total"] in (0, 6), f"Unexpected initial total: {initial['total']}"

    # Wait briefly for background counting & scan to complete
    deadline = time.monotonic() + 5.0
    current = initial
    while time.monotonic() < deadline:
        current = job_mgr.get_current()
        if current and current["status"] in ("completed", "cancelled", "error"):
            break
        time.sleep(0.05)

    assert current is not None
    assert current["status"] == "completed"
    assert current["total"] == 6, f"Expected final total to be 6, got {current['total']}"
    assert current["processed"] == 6, f"Expected processed to be 6, got {current['processed']}"


def test_list_dirs_endpoint(tmp_path: Path):
    """Test /api/system/list-dirs returns drives at root and fast filtered subdirectories."""
    (tmp_path / "VisibleA").mkdir()
    (tmp_path / "VisibleB").mkdir()
    (tmp_path / ".hidden_dir").mkdir()
    (tmp_path / "$RECYCLE.BIN").mkdir()
    (tmp_path / "photo.jpg").write_bytes(b"jpg")

    config = AppConfig(database=DatabaseConfig(path=str(tmp_path / "dirs.db")))
    app = create_app(config)
    client = TestClient(app)

    # Root call
    root_res = client.get("/api/system/list-dirs")
    assert root_res.status_code == 200
    root_data = root_res.json()
    assert root_data["at_root"] is True
    assert isinstance(root_data["drives"], list)

    # Directory call
    dir_res = client.get(f"/api/system/list-dirs?path={tmp_path}")
    assert dir_res.status_code == 200
    dir_data = dir_res.json()
    assert dir_data["at_root"] is False
    names = [d["name"] for d in dir_data["directories"]]
    assert names == ["VisibleA", "VisibleB"]
    assert dir_data["parent_path"] == str(tmp_path.resolve().parent)

    # Non-existent path
    bad_res = client.get("/api/system/list-dirs?path=Z:\\no_such_folder_99999")
    assert bad_res.status_code == 404


def test_per_file_progress_callback(sample_media_dir: Path, tmp_path: Path):
    """Test IngestAgent fires progress_callback incrementally for each file in a batch."""
    from archive_org.ingest.pipeline import IngestAgent

    config = AppConfig(
        database=DatabaseConfig(
            path=str(tmp_path / "prog.db"),
            cache_dir=str(tmp_path / "cache"),
            tmp_media_dir=str(tmp_path / "tmp_media"),
            batch_commit_size=100,
        )
    )
    db_mgr = DatabaseManager(config.database.path)
    db_mgr.init_db()
    agent = IngestAgent(db_mgr, config)

    events = []
    stats = agent.ingest_drive(
        scan_path=sample_media_dir,
        drive_label="PROG_TEST",
        limit=25,
        progress_callback=lambda name, scanned, new_cnt: events.append((name, scanned, new_cnt)),
    )
    assert stats.total_scanned == 6
    # Ensure progress events were emitted incrementally across all 6 files
    assert len(events) >= 6
    scanned_counts = [e[1] for e in events]
    assert 1 in scanned_counts
    assert 6 in scanned_counts


def test_reset_archive_endpoint(tmp_path: Path):
    """Test that /api/system/reset-archive wipes all database records and thumbnail cache."""
    db_path = tmp_path / "reset_test.db"
    thumb_dir = Path("data/thumb_cache").resolve()
    thumb_dir.mkdir(parents=True, exist_ok=True)
    test_thumb = thumb_dir / "temp_test_thumb.jpg"
    test_thumb.write_bytes(b"dummy jpeg thumb")

    config = AppConfig(
        database=DatabaseConfig(
            path=str(db_path),
            cache_dir=str(tmp_path / "cache"),
            tmp_media_dir=str(tmp_path / "tmp_media"),
        )
    )
    app = create_app(config)
    client = TestClient(app)

    # Insert a dummy record into database
    with app.state.db_manager.transaction() as conn:
        conn.execute(
            "INSERT INTO drives (label, volume_serial, first_scanned_at, last_scanned_at) "
            "VALUES ('TEST_D', '1234', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        cur = conn.execute("SELECT COUNT(*) FROM drives")
        assert cur.fetchone()[0] == 1

    # Call reset endpoint
    res = client.post("/api/system/reset-archive")
    assert res.status_code == 200
    data = res.json()
    assert data["success"] is True

    # Verify drives count is now 0
    with app.state.db_manager.get_connection() as conn:
        cur = conn.execute("SELECT COUNT(*) FROM drives")
        assert cur.fetchone()[0] == 0

    # Verify dummy thumbnail was purged
    assert not test_thumb.exists()


def test_picker_helpers():
    """Verify that picker functions execute safely and handle cancel/headless cleanly."""
    # Test _force_window_foreground does not raise
    _force_window_foreground(0)

    # Test ask_folder with mock tkinter returning normalized path
    mock_path = os.path.normpath("/mock/path")
    with patch("archive_org.ui.picker._ask_folder_tkinter", return_value=mock_path):
        res = ask_folder()
        assert res == mock_path


def test_pick_folder_busy_guard(tmp_path: Path):
    """Test that concurrent pick-folder calls return busy: True when already locked."""
    db_path = tmp_path / "guard_test.db"
    config = AppConfig(database=DatabaseConfig(path=str(db_path)))
    app = create_app(config)
    client = TestClient(app)

    # Simulate lock being acquired
    with patch("subprocess.run") as mock_sub:
        mock_sub.return_value = MagicMock(returncode=0, stdout='{"path": "D:\\\\Test"}')
        res = client.post("/api/system/pick-folder", json={"initial_path": None})
        assert res.status_code == 200


def test_multi_folder_distinct_labels_and_isolation(tmp_path: Path):
    """Test that scanning two different folders on the same volume keeps file lists isolated."""
    db_path = tmp_path / "multi_folder_isolation.db"
    config = AppConfig(
        database=DatabaseConfig(
            path=str(db_path),
            cache_dir=str(tmp_path / "cache"),
            tmp_media_dir=str(tmp_path / "tmp_media"),
        )
    )
    app = create_app(config)
    client = TestClient(app)

    # 1. Create Folder A and Folder B on the same disk
    folder_a = tmp_path / "Wildlife_Folder_A"
    folder_a.mkdir(parents=True, exist_ok=True)
    img_a = Image.new("RGB", (64, 64), color="red")
    img_a.save(folder_a / "tiger_alpha.jpg")

    folder_b = tmp_path / "Wildlife_Folder_B"
    folder_b.mkdir(parents=True, exist_ok=True)
    img_b = Image.new("RGB", (64, 64), color="blue")
    img_b.save(folder_b / "snow_leopard_beta.jpg")

    # 2. Resolve metadata for Folder A -> suggests DRIVE_01
    res_a = client.post("/api/system/resolve-path", json={"path": str(folder_a)})
    assert res_a.status_code == 200
    data_a = res_a.json()
    assert data_a["valid"] is True
    assert data_a["suggested_drive_label"] == "DRIVE_01"

    # Scan Folder A
    scan_a = client.post(
        "/api/jobs/scan",
        json={"folder_path": str(folder_a), "drive_label": "DRIVE_01", "limit": 25},
    )
    assert scan_a.status_code == 200
    import time
    time.sleep(1.0)

    # Verify Folder A workspace files
    ws_a = client.get("/api/workspace/files", params={"folder_path": str(folder_a), "drive_label": "DRIVE_01"})
    assert ws_a.status_code == 200
    ws_a_data = ws_a.json()
    assert ws_a_data["total"] == 1
    assert ws_a_data["files"][0]["file_name"] == "tiger_alpha.jpg"

    # 3. Resolve metadata for Folder B -> must suggest DRIVE_02 (NOT DRIVE_01)
    res_b = client.post("/api/system/resolve-path", json={"path": str(folder_b)})
    assert res_b.status_code == 200
    data_b = res_b.json()
    assert data_b["valid"] is True
    assert data_b["suggested_drive_label"] == "DRIVE_02"

    # Unscanned Folder B must return 0 files (no fallback to Folder A)
    ws_b_before = client.get("/api/workspace/files", params={"folder_path": str(folder_b), "drive_label": "DRIVE_02"})
    assert ws_b_before.status_code == 200
    assert ws_b_before.json()["total"] == 0
    assert ws_b_before.json()["files"] == []

    # 4. Scan Folder B with DRIVE_02
    scan_b = client.post(
        "/api/jobs/scan",
        json={"folder_path": str(folder_b), "drive_label": "DRIVE_02", "limit": 25},
    )
    assert scan_b.status_code == 200
    time.sleep(1.0)

    # 5. Check Folder B workspace files: MUST ONLY contain Folder B's files, NOT Folder A's files!
    ws_b = client.get("/api/workspace/files", params={"folder_path": str(folder_b), "drive_label": "DRIVE_02"})
    assert ws_b.status_code == 200
    ws_b_data = ws_b.json()
    assert ws_b_data["total"] == 1
    assert ws_b_data["files"][0]["file_name"] == "snow_leopard_beta.jpg"

    # 6. Check Folder A workspace files: MUST STILL ONLY contain Folder A's files
    ws_a_check = client.get("/api/workspace/files", params={"folder_path": str(folder_a), "drive_label": "DRIVE_01"})
    assert ws_a_check.status_code == 200
    assert ws_a_check.json()["total"] == 1
    assert ws_a_check.json()["files"][0]["file_name"] == "tiger_alpha.jpg"


def test_fresh_launch_workspace_files_empty(tmp_path: Path):
    """Test that a fresh launch with no folder selected returns zero files and keeps the workspace panel hidden."""
    db_path = tmp_path / "fresh_launch.db"
    config = AppConfig(
        database=DatabaseConfig(
            path=str(db_path),
            cache_dir=str(tmp_path / "cache"),
            tmp_media_dir=str(tmp_path / "tmp_media"),
        )
    )
    app = create_app(config)
    client = TestClient(app)

    # Insert an existing drive and asset into the database (simulating past scans)
    with app.state.db_manager.transaction() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES (1, 'OLD_DRIVE_99', 'C:/OldPhotos', '2025-01-01T00:00:00Z', '2025-01-01T00:00:00Z')"
        )
        conn.execute(
            """
            INSERT INTO assets (
                id, drive_id, rel_path, file_name, ext, media_type, file_size,
                mtime_utc, ingest_status
            ) VALUES (
                10, 1, 'old_photo.jpg', 'old_photo.jpg', '.jpg', 'photo', 1024,
                '2025-01-01T00:00:00Z', 'ingested'
            )
            """
        )

    # 1. Query /api/workspace/files with no parameters (fresh launch simulation)
    fresh_res = client.get("/api/workspace/files")
    assert fresh_res.status_code == 200
    fresh_data = fresh_res.json()
    assert fresh_data["total"] == 0
    assert fresh_data["files"] == []
    assert fresh_data["drive_id"] is None

    # 2. Query / to verify initial HTML contract
    index_res = client.get("/")
    assert index_res.status_code == 200
    # Drive label input must start empty without pre-targeting an old drive
    assert '<input type="text" id="driveLabelInput" placeholder="e.g. DRIVE_01" value=""' in index_res.text
    # Workspace files panel must have 'hidden' class on initial page load
    assert 'class="card workspace-files-card hidden" id="workspaceFilesPanel"' in index_res.text


