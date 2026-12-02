"""Phase 2 tests: custom_filename_stem migration, inline edit API, batch rename, collision, rollback, and case-only rename."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from archive_org.config import AppConfig
from archive_org.db import DatabaseManager
from archive_org.organizer.engine import RelocationEngine
from archive_org.organizer.planner import create_in_place_rename_plan
from archive_org.ui.app import create_app


def _seed_drive(db: DatabaseManager, root: Path, label: str = "D_TEST") -> int:
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (label, str(root.resolve())),
        )
        return cur.lastrowid


def test_idempotent_custom_filename_stem_migration(tmp_path: Path) -> None:
    """init_db() safely adds custom_filename_stem to an existing DB without losing data."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE drives (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT NOT NULL UNIQUE,
            volume_serial TEXT,
            mount_point_last TEXT,
            first_scanned_at TEXT NOT NULL,
            last_scanned_at TEXT NOT NULL
        );
        CREATE TABLE assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            drive_id INTEGER NOT NULL REFERENCES drives(id),
            group_id INTEGER,
            rel_path TEXT NOT NULL,
            file_name TEXT NOT NULL,
            ext TEXT NOT NULL,
            media_type TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            mtime_utc TEXT NOT NULL,
            blake3_hash TEXT,
            is_duplicate_of_asset_id INTEGER,
            burst_id INTEGER,
            is_burst_hero INTEGER DEFAULT 0,
            captured_at_utc TEXT,
            ingest_status TEXT NOT NULL DEFAULT 'ingested',
            omni_tag_status TEXT NOT NULL DEFAULT 'pending'
        );
        INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at)
        VALUES ('OLD', 'C:/old', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc)
        VALUES (1, 'a.jpg', 'a.jpg', '.jpg', 'photo', 100, '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    db = DatabaseManager(db_path)
    db.init_db()
    # Run twice to confirm idempotency
    db.init_db()

    with db.get_connection() as c2:
        cols = {r["name"] for r in c2.execute("PRAGMA table_info(assets);").fetchall()}
        assert "custom_filename_stem" in cols
        row = c2.execute("SELECT file_name FROM assets WHERE id = 1").fetchone()
        assert row["file_name"] == "a.jpg"


def test_patch_filename_sanitization_group_sync_and_reset(tmp_path: Path) -> None:
    """PATCH /api/assets/{id}/filename strips ext, sanitizes, syncs group_id, and resets on blank."""
    db_path = tmp_path / "patch.db"
    db = DatabaseManager(db_path)
    db.init_db()
    folder = tmp_path / "photos"
    folder.mkdir()
    drive_id = _seed_drive(db, folder)

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, '.', 'IMG_001')",
            (drive_id,),
        )
        gid = cur.lastrowid

        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status) "
            "VALUES (?, ?, 'IMG_001.CR3', 'IMG_001.CR3', '.CR3', 'raw_photo', 100, '2026-01-01T00:00:00Z', 'ingested', 'done')",
            (drive_id, gid),
        )
        raw_id = cur.lastrowid
        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status) "
            "VALUES (?, ?, 'IMG_001.JPG', 'IMG_001.JPG', '.JPG', 'photo', 50, '2026-01-01T00:00:00Z', 'ingested', 'done')",
            (drive_id, gid),
        )
        jpg_id = cur.lastrowid

        cur.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, audio_events_json, speech_transcript,
                has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_bird', 'Monal', 0.9,
                      'perched', 'golden_hour', 'medium_habitat', 5, 1,
                      'Monal', '', '[]', '', 0, '{}', '2026-01-01T00:00:00Z', 'ai_monal_perched')
            """,
            (jpg_id,),
        )

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))

    # 1. Invalid characters only -> 400
    r_bad = client.patch(f"/api/assets/{jpg_id}/filename", json={"new_stem": "///***"})
    assert r_bad.status_code == 400

    # 2. Extension accidentally included + spaces/illegal chars -> stripped & sanitized & synced to group
    r_ok = client.patch(f"/api/assets/{jpg_id}/filename", json={"new_stem": "  Snow Leopard: Trail.JPG  "})
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert data["effective_stem"] == "Snow_Leopard_Trail"
    assert data["new_file_name"] == "Snow_Leopard_Trail.JPG"
    assert data["is_custom"] is True

    with db.get_connection() as conn:
        raw_custom = conn.execute("SELECT custom_filename_stem FROM assets WHERE id = ?", (raw_id,)).fetchone()[0]
        assert raw_custom == "Snow_Leopard_Trail"

    # 3. Blank resets custom_filename_stem to NULL and reverts to AI suggested_filename
    r_reset = client.patch(f"/api/assets/{jpg_id}/filename", json={"new_stem": "   "})
    assert r_reset.status_code == 200
    assert r_reset.json()["is_custom"] is False
    assert r_reset.json()["effective_stem"] == "ai_monal_perched"


def test_batch_rename_execute_collision_group_sync_and_rollback(tmp_path: Path) -> None:
    """Preview, execute, collision numbering (_01), group sync, and rollback all work end-to-end."""
    db_path = tmp_path / "batch.db"
    db = DatabaseManager(db_path)
    db.init_db()
    folder = tmp_path / "shoot"
    folder.mkdir()

    # Create RAW+JPG pair + a second standalone JPG that wants the same target name
    (folder / "DSC_0001.CR3").write_bytes(b"raw1")
    (folder / "DSC_0001.JPG").write_bytes(b"jpg1")
    (folder / "DSC_0002.JPG").write_bytes(b"jpg2")

    drive_id = _seed_drive(db, folder)

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, '.', 'DSC_0001')",
            (drive_id,),
        )
        g1 = cur.lastrowid
        cur.execute(
            "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, '.', 'DSC_0002')",
            (drive_id,),
        )
        g2 = cur.lastrowid

        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, ?, 'DSC_0001.CR3', 'DSC_0001.CR3', '.CR3', 'raw_photo', 4, '2026-01-01T00:00:00Z', 'ingested', 'done', 'tiger_trail')",
            (drive_id, g1),
        )
        a1 = cur.lastrowid
        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, ?, 'DSC_0001.JPG', 'DSC_0001.JPG', '.JPG', 'photo', 4, '2026-01-01T00:00:00Z', 'ingested', 'done', 'tiger_trail')",
            (drive_id, g1),
        )
        a2 = cur.lastrowid
        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, ?, 'DSC_0002.JPG', 'DSC_0002.JPG', '.JPG', 'photo', 4, '2026-01-01T00:00:00Z', 'ingested', 'done', 'tiger_trail')",
            (drive_id, g2),
        )
        a3 = cur.lastrowid

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))

    # Preview
    r_prev = client.post("/api/workspace/batch-rename/preview", json={"drive_id": drive_id, "asset_ids": [a1, a3]})
    assert r_prev.status_code == 200
    prev = r_prev.json()
    assert prev["total_assets"] == 3  # a2 pulled in automatically via group_id g1
    assert prev["total_groups"] == 2
    assert prev["collisions_resolved"] == 1

    # Execute
    r_exec = client.post("/api/workspace/batch-rename/execute", json={"drive_id": drive_id, "asset_ids": [a1, a3]})
    assert r_exec.status_code == 200
    ex = r_exec.json()
    assert ex["success"] is True
    assert ex["success_count"] == 3
    run_id = ex["run_id"]

    assert (folder / "tiger_trail.CR3").is_file()
    assert (folder / "tiger_trail.JPG").is_file()
    assert (folder / "tiger_trail_01.JPG").is_file()
    assert not (folder / "DSC_0001.CR3").exists()

    with db.get_connection() as conn:
        grp1 = conn.execute("SELECT file_stem FROM asset_groups WHERE id = ?", (g1,)).fetchone()[0]
        grp2 = conn.execute("SELECT file_stem FROM asset_groups WHERE id = ?", (g2,)).fetchone()[0]
        assert grp1 == "tiger_trail"
        assert grp2 == "tiger_trail_01"

    # Rollback
    r_undo = client.post("/api/organize/rollback", json={"run_id": run_id})
    assert r_undo.status_code == 200
    assert r_undo.json()["restored_count"] == 3
    assert (folder / "DSC_0001.CR3").is_file()
    assert (folder / "DSC_0001.JPG").is_file()
    assert (folder / "DSC_0002.JPG").is_file()

    with db.get_connection() as conn:
        f1 = conn.execute("SELECT file_name FROM assets WHERE id = ?", (a1,)).fetchone()[0]
        assert f1 == "DSC_0001.CR3"


def test_windows_case_only_rename_and_rollback(tmp_path: Path) -> None:
    """Case-only renames (e.g. Tiger.mp4 -> tiger.mp4) succeed and roll back on Windows."""
    db_path = tmp_path / "case.db"
    db = DatabaseManager(db_path)
    db.init_db()
    folder = tmp_path / "vid"
    folder.mkdir()
    (folder / "Tiger_Clip.mp4").write_bytes(b"video")

    drive_id = _seed_drive(db, folder)
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, 'Tiger_Clip.mp4', 'Tiger_Clip.mp4', '.mp4', 'video', 5, '2026-01-01T00:00:00Z', 'ingested', 'done', 'tiger_clip')",
            (drive_id,),
        )
        aid = cur.lastrowid

    plan = create_in_place_rename_plan(db, drive_id=drive_id, asset_ids=[aid])
    assert plan.total_assets == 1
    assert plan.operations[0].new_abs_path.name == "tiger_clip.mp4"

    engine = RelocationEngine(db)
    report = engine.execute_plan(plan)
    assert report.success_count == 1
    assert report.failed_count == 0
    actual_names = [p.name for p in folder.iterdir()]
    assert actual_names == ["tiger_clip.mp4"]

    rb = engine.rollback_run(report.run_id)
    assert rb.restored_count == 1
    actual_names_after = [p.name for p in folder.iterdir()]
    assert actual_names_after == ["Tiger_Clip.mp4"]
