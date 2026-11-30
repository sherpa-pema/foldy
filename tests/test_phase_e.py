import os
import shutil
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.organizer.rules import sanitize_path_segment, build_destination_path
from archive_org.organizer.planner import create_organization_plan
from archive_org.organizer.engine import RelocationEngine
from archive_org.ui.app import create_app


def test_path_sanitization_and_templating():
    # Sanitization
    assert sanitize_path_segment("Snow Leopard / High Altitude") == "Snow_Leopard_High_Altitude"
    assert sanitize_path_segment("Sony: 70-200mm* <GM>?") == "Sony_70-200mm_GM"
    assert sanitize_path_segment("  ...test...  ") == "test"
    assert sanitize_path_segment("", fallback="Fallback") == "Fallback"

    # Destination path templating
    meta = {
        "category": "Mammal",
        "species_common": "Snow Leopard",
        "captured_at_utc": "2024-05-12T14:32:05Z",
        "aesthetic_score": 4.8,
    }
    root = Path("C:/Archive_Root")
    dest = build_destination_path(root, meta, "_DSC1234", ".arw")

    assert dest == (root / "Mammal" / "Snow_Leopard" / "2024-05" / "_DSC1234.arw").resolve()


def test_stem_grouping_and_collision_resolution(tmp_path: Path):
    """Verify RAW + JPG + XMP move together as an atomic stem group with collision resolution."""
    db_file = tmp_path / "test_organize_plan.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    src_drive_dir = tmp_path / "drive_src"
    src_drive_dir.mkdir()
    target_dir = tmp_path / "organized"
    target_dir.mkdir()

    # Create dummy group of 3 files: RAW, JPG, XMP
    f_raw = src_drive_dir / "_DSC1000.ARW"
    f_jpg = src_drive_dir / "_DSC1000.JPG"
    f_xmp = src_drive_dir / "_DSC1000.ARW.xmp"
    f_raw.write_bytes(b"RAW_DATA_1000")
    f_jpg.write_bytes(b"JPG_DATA_1000")
    f_xmp.write_bytes(b"XMP_DATA_1000")

    now = "2026-11-24T10:00:00Z"
    with db_mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'DRIVE_A', 'SER1', ?, ?, ?)",
            (str(src_drive_dir), now, now),
        )
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO asset_groups (id, drive_id, parent_rel_dir, file_stem) VALUES (1, 1, '', '_DSC1000')"
        )
        # Assets
        cur.execute("""
            INSERT INTO assets (id, drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (1, 1, 1, '_DSC1000.ARW', '_DSC1000.ARW', '.arw', 'raw_photo', 13, ?, '2024-05-10T12:00:00Z', 'ingested', 1)
        """, (now,))
        cur.execute("""
            INSERT INTO assets (id, drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (2, 1, 1, '_DSC1000.JPG', '_DSC1000.JPG', '.jpg', 'photo', 13, ?, '2024-05-10T12:00:00Z', 'ingested', 0)
        """, (now,))
        cur.execute("""
            INSERT INTO assets (id, drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (3, 1, 1, '_DSC1000.ARW.xmp', '_DSC1000.ARW.xmp', '.xmp', 'sidecar', 13, ?, '2024-05-10T12:00:00Z', 'ingested', 0)
        """, (now,))

        # Hero tags (inherited by all members of group 1)
        cur.execute("""
            INSERT INTO omni_tags (asset_id, category, species_common, aesthetic_score, tagged_at)
            VALUES (1, 'Mammal', 'Snow Leopard', 4.5, ?)
        """, (now,))

    # Create a pre-existing file in the destination to force a collision
    collision_path = target_dir / "Mammal" / "Snow_Leopard" / "2024-05" / "_DSC1000.arw"
    collision_path.parent.mkdir(parents=True, exist_ok=True)
    collision_path.write_text("EXISTING_COLLISION")

    # Generate plan
    plan = create_organization_plan(db_mgr, 1, target_dir)

    assert plan.total_assets == 3
    assert plan.total_groups == 1
    assert plan.collisions_resolved == 1

    # All 3 files must share the disambiguated stem `_DSC1000_01`
    planned_dests = [str(op.new_abs_path) for op in plan.operations]
    assert any("_dsc1000_01.arw" in p.lower() for p in planned_dests)
    assert any("_dsc1000_01.jpg" in p.lower() for p in planned_dests)
    assert any("_dsc1000_01.xmp" in p.lower() for p in planned_dests)


def test_atomic_execution_and_reversible_rollback(tmp_path: Path):
    """Test full execution of move operations with two-way journaling and complete rollback."""
    db_file = tmp_path / "test_exec_rollback.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    src_dir = tmp_path / "source_media"
    src_dir.mkdir()
    target_dir = tmp_path / "target_media"
    target_dir.mkdir()

    # Create source media files
    f1 = src_dir / "tiger.jpg"
    f2 = src_dir / "tiger.xmp"
    f1.write_bytes(b"TIGER_IMAGE")
    f2.write_bytes(b"TIGER_SIDECAR")

    now = "2026-11-24T10:00:00Z"
    with db_mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'TIGER_DRIVE', 'SER2', ?, ?, ?)",
            (str(src_dir), now, now),
        )
        conn.execute("INSERT INTO asset_groups (id, drive_id, parent_rel_dir, file_stem) VALUES (1, 1, '', 'tiger')")
        conn.execute("""
            INSERT INTO assets (id, drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (10, 1, 1, 'tiger.jpg', 'tiger.jpg', '.jpg', 'photo', 11, ?, '2025-02-14T08:00:00Z', 'ingested', 1)
        """, (now,))
        conn.execute("""
            INSERT INTO assets (id, drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (11, 1, 1, 'tiger.xmp', 'tiger.xmp', '.xmp', 'sidecar', 13, ?, '2025-02-14T08:00:00Z', 'ingested', 0)
        """, (now,))
        conn.execute("""
            INSERT INTO omni_tags (asset_id, category, species_common, aesthetic_score, tagged_at)
            VALUES (10, 'Mammal', 'Bengal Tiger', 4.8, ?)
        """, (now,))

    # 1. Plan
    plan = create_organization_plan(db_mgr, 1, target_dir, mode="move")
    assert plan.total_assets == 2

    # 2. Execute
    engine = RelocationEngine(db_mgr)
    report = engine.execute_plan(plan)
    assert report.success_count == 2
    assert report.failed_count == 0

    # Source files should be moved from source
    assert not f1.exists()
    assert not f2.exists()

    # Destination files should exist in target
    dest1 = plan.operations[0].new_abs_path
    dest2 = plan.operations[1].new_abs_path
    assert dest1.exists()
    assert dest2.exists()

    # Verify rename_journal
    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT status FROM rename_journal WHERE run_id = ?", (plan.run_id,))
        statuses = [r[0] for r in cur.fetchall()]
        assert statuses == ["success", "success"]

        # Check updated rel_path in assets
        cur.execute("SELECT rel_path, file_name FROM assets WHERE id = 10")
        row = cur.fetchone()
        assert "Mammal" in row["rel_path"] or "Bengal_Tiger" in row["rel_path"]

    # 3. Rollback
    rollback_rep = engine.rollback_run(plan.run_id)
    assert rollback_rep.restored_count == 2
    assert rollback_rep.failed_count == 0

    # Files must be restored at original source locations!
    assert f1.exists()
    assert f2.exists()
    assert f1.read_bytes() == b"TIGER_IMAGE"
    assert f2.read_bytes() == b"TIGER_SIDECAR"

    # Destination files should no longer be at target
    assert not dest1.exists()
    assert not dest2.exists()

    # Check journal statuses updated to 'rolled_back'
    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT status FROM rename_journal WHERE run_id = ?", (plan.run_id,))
        statuses = [r[0] for r in cur.fetchall()]
        assert statuses == ["rolled_back", "rolled_back"]

        # Assets table paths restored
        cur.execute("SELECT rel_path, file_name FROM assets WHERE id = 10")
        row = cur.fetchone()
        assert row["file_name"] == "tiger.jpg"


def test_organize_ui_api_endpoints(tmp_path: Path):
    """Test preview, execute, rollback, and history endpoints via FastAPI TestClient."""
    db_file = tmp_path / "test_api_organize.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    config = AppConfig()
    config.database.path = str(db_file)
    config.database.cache_dir = str(tmp_path / "cache")

    src_dir = tmp_path / "api_src"
    src_dir.mkdir()
    target_dir = tmp_path / "api_target"
    target_dir.mkdir()

    f = src_dir / "hawk.jpg"
    f.write_bytes(b"HAWK_PHOTO")

    now = "2026-11-24T10:00:00Z"
    with db_mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'HAWK_DRIVE', 'SER3', ?, ?, ?)",
            (str(src_dir), now, now),
        )
        conn.execute("""
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, is_burst_hero)
            VALUES (100, 1, 'hawk.jpg', 'hawk.jpg', '.jpg', 'photo', 10, ?, '2024-03-01T10:00:00Z', 'ingested', 1)
        """, (now,))
        conn.execute("""
            INSERT INTO omni_tags (asset_id, category, species_common, aesthetic_score, tagged_at)
            VALUES (100, 'Bird', 'Red-tailed Hawk', 4.2, ?)
        """, (now,))

    app = create_app(config)
    client = TestClient(app)

    # 1. Preview
    res_prev = client.post(
        "/api/organize/preview",
        json={"drive_id": 1, "target_root": str(target_dir), "mode": "copy"},
    )
    assert res_prev.status_code == 200
    data_prev = res_prev.json()
    assert data_prev["total_assets"] == 1
    assert "Red-tailed_Hawk" in data_prev["sample_operations"][0]["new_path"]

    # 2. Execute
    res_exec = client.post(
        "/api/organize/execute",
        json={"drive_id": 1, "target_root": str(target_dir), "mode": "copy"},
    )
    assert res_exec.status_code == 200
    data_exec = res_exec.json()
    assert data_exec["success"] is True
    assert data_exec["success_count"] == 1
    run_id = data_exec["run_id"]

    # 3. History
    res_hist = client.get("/api/organize/history")
    assert res_hist.status_code == 200
    runs = res_hist.json()["runs"]
    assert any(r["run_id"] == run_id for r in runs)

    # 4. Rollback
    res_roll = client.post("/api/organize/rollback", json={"run_id": run_id})
    assert res_roll.status_code == 200
    data_roll = res_roll.json()
    assert data_roll["success"] is True
    assert data_roll["restored_count"] == 1
