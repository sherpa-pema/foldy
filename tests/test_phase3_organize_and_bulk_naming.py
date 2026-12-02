"""Phase 3 tests: AI/custom tokens in rules/planner, pure dry-run, bulk naming API, and organize history/rollback."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from archive_org.config import AppConfig
from archive_org.db import DatabaseManager
from archive_org.organizer.planner import create_organization_plan
from archive_org.organizer.rules import build_destination_path
from archive_org.ui.app import create_app


def _seed_drive(db: DatabaseManager, root: Path, label: str = "ORG_DRIVE") -> int:
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (label, mount_point_last, first_scanned_at, last_scanned_at) "
            "VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (label, str(root.resolve())),
        )
        return cur.lastrowid


def test_build_destination_path_ai_tokens_and_yyyymmdd(tmp_path: Path) -> None:
    """build_destination_path supports {YYYYMMDD}, {suggested_filename}, {new_stem}, and falls back to {stem}."""
    meta = {
        "category": "wildlife_mammal",
        "species_common": "Snow Leopard",
        "captured_at_utc": "2024-05-12T14:30:00Z",
        "aesthetic_score": 5,
        "suggested_filename": "snow_leopard_ridge",
    }
    dest = build_destination_path(
        tmp_path,
        meta,
        file_stem="DSC_0001",
        file_ext=".ARW",
        pattern="{YYYY}/{YYYYMMDD}_{suggested_filename}{ext}",
    )
    assert dest == (tmp_path / "2024" / "20240512_snow_leopard_ridge.arw").resolve()

    meta_empty_ai = dict(meta, suggested_filename="")
    dest_fb = build_destination_path(
        tmp_path,
        meta_empty_ai,
        file_stem="DSC_0001",
        file_ext=".ARW",
        pattern="{YYYYMMDD}_{new_stem}{ext}",
    )
    assert dest_fb == (tmp_path / "20240512_DSC_0001.arw").resolve()


def test_create_organization_plan_pure_dry_run_and_custom_stem(tmp_path: Path) -> None:
    """create_organization_plan does not create target_root on disk and prefers custom_filename_stem."""
    db_path = tmp_path / "org.db"
    db = DatabaseManager(db_path)
    db.init_db()

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "IMG_100.JPG").write_bytes(b"img")

    target_root = tmp_path / "organized_dry_run"
    drive_id = _seed_drive(db, src_dir)

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, 'IMG_100.JPG', 'IMG_100.JPG', '.JPG', 'photo', 3, '2025-03-01T00:00:00Z', '2025-03-01T10:00:00Z', 'ingested', 'done', 'custom_tiger_shot')",
            (drive_id,),
        )

    plan = create_organization_plan(
        db,
        drive_id=drive_id,
        target_root=target_root,
        pattern="{YYYY}/{YYYYMMDD}_{suggested_filename}{ext}",
        mode="copy",
    )
    assert not target_root.exists()
    assert plan.total_assets == 1
    assert plan.operations[0].new_abs_path.name == "20250301_custom_tiger_shot.jpg"


def test_bulk_name_modes_and_group_sync(tmp_path: Path) -> None:
    """POST /api/workspace/bulk-name handles template, find_replace, affix, and reset with group sync."""
    db_path = tmp_path / "bulk.db"
    db = DatabaseManager(db_path)
    db.init_db()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    drive_id = _seed_drive(db, src_dir)

    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem) VALUES (?, '.', 'DSC_1')",
            (drive_id,),
        )
        gid = cur.lastrowid

        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, omni_tag_status) "
            "VALUES (?, ?, 'DSC_1.CR3', 'DSC_1.CR3', '.CR3', 'raw_photo', 10, '2025-02-14T00:00:00Z', '2025-02-14T08:00:00Z', 'ingested', 'done')",
            (drive_id, gid),
        )
        raw_id = cur.lastrowid
        cur.execute(
            "INSERT INTO assets (drive_id, group_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, omni_tag_status) "
            "VALUES (?, ?, 'DSC_1.JPG', 'DSC_1.JPG', '.JPG', 'photo', 10, '2025-02-14T00:00:00Z', '2025-02-14T08:00:00Z', 'ingested', 'done')",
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
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_bird', 'Sarus Crane', 0.9,
                      'in_flight', 'golden_hour', 'wide_establishing', 5, 1,
                      'Crane', '', '[]', '', 0, '{}', '2025-02-14T08:00:00Z', 'sarus_crane_flight')
            """,
            (jpg_id,),
        )

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))

    # 1. Template mode (passing both siblings counts as 1 group update)
    r_tpl = client.post(
        "/api/workspace/bulk-name",
        json={
            "drive_id": drive_id,
            "asset_ids": [raw_id, jpg_id],
            "mode": "template",
            "template": "{YYYYMMDD}_{suggested_filename}",
        },
    )
    assert r_tpl.status_code == 200
    assert r_tpl.json()["updated_count"] == 1

    with db.get_connection() as conn:
        stems = conn.execute("SELECT custom_filename_stem FROM assets ORDER BY id").fetchall()
        assert stems[0][0] == "20250214_sarus_crane_flight"
        assert stems[1][0] == "20250214_sarus_crane_flight"

    # 2. Find & replace
    r_fr = client.post(
        "/api/workspace/bulk-name",
        json={
            "drive_id": drive_id,
            "asset_ids": [jpg_id],
            "mode": "find_replace",
            "find_text": "sarus_crane",
            "replace_text": "crane",
        },
    )
    assert r_fr.status_code == 200
    with db.get_connection() as conn:
        assert conn.execute("SELECT custom_filename_stem FROM assets WHERE id = ?", (raw_id,)).fetchone()[0] == "20250214_crane_flight"

    # 3. Affix
    r_aff = client.post(
        "/api/workspace/bulk-name",
        json={
            "drive_id": drive_id,
            "asset_ids": [jpg_id],
            "mode": "affix",
            "prefix": "bardiya_",
            "suffix": "_hero",
        },
    )
    assert r_aff.status_code == 200
    with db.get_connection() as conn:
        assert conn.execute("SELECT custom_filename_stem FROM assets WHERE id = ?", (jpg_id,)).fetchone()[0] == "bardiya_20250214_crane_flight_hero"

    # 4. Reset
    r_rst = client.post(
        "/api/workspace/bulk-name",
        json={"drive_id": drive_id, "asset_ids": [jpg_id], "mode": "reset"},
    )
    assert r_rst.status_code == 200
    with db.get_connection() as conn:
        assert conn.execute("SELECT custom_filename_stem FROM assets WHERE id = ?", (raw_id,)).fetchone()[0] is None


def test_organize_execute_history_and_rollback(tmp_path: Path) -> None:
    """Executing an organize plan records history in /api/organize/history and rolls back cleanly."""
    db_path = tmp_path / "hist.db"
    db = DatabaseManager(db_path)
    db.init_db()

    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    (src_dir / "clip.mp4").write_bytes(b"video-bytes")

    drive_id = _seed_drive(db, src_dir)
    with db.transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO assets (drive_id, rel_path, file_name, ext, media_type, file_size, mtime_utc, captured_at_utc, ingest_status, omni_tag_status, custom_filename_stem) "
            "VALUES (?, 'clip.mp4', 'clip.mp4', '.mp4', 'video', 11, '2025-01-10T00:00:00Z', '2025-01-10T12:00:00Z', 'ingested', 'done', 'tiger_bardiya')",
            (drive_id,),
        )
        aid = cur.lastrowid
        cur.execute(
            """
            INSERT INTO omni_tags (
                asset_id, model_name, category, species_common, species_confidence,
                behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                visual_caption, audio_summary, audio_events_json, speech_transcript,
                has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
            ) VALUES (?, 'Liquid-LFM3-Omni-2B', 'wildlife_mammal', 'Bengal Tiger', 0.95,
                      'walking_or_running', 'golden_hour', 'medium_habitat', 5, 1,
                      'Tiger', '', '[]', '', 0, '{}', '2025-01-10T12:00:00Z', 'tiger_bardiya')
            """,
            (aid,),
        )

    cfg = AppConfig()
    cfg.database.path = str(db_path)
    client = TestClient(create_app(cfg))

    r_exec = client.post(
        "/api/organize/execute",
        json={
            "drive_id": drive_id,
            "target_root": str(dst_dir),
            "pattern": "{YYYY}/{YYYYMMDD}_{suggested_filename}{ext}",
            "mode": "move",
            "only_tagged": True,
        },
    )
    assert r_exec.status_code == 200
    ex = r_exec.json()
    assert ex["success"] is True
    assert ex["success_count"] == 1
    run_id = ex["run_id"]
    assert (dst_dir / "2025" / "20250110_tiger_bardiya.mp4").is_file()
    assert not (src_dir / "clip.mp4").exists()

    r_hist = client.get("/api/organize/history")
    assert r_hist.status_code == 200
    runs = r_hist.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["run_id"] == run_id
    assert runs[0]["success_count"] == 1

    r_rb = client.post("/api/organize/rollback", json={"run_id": run_id})
    assert r_rb.status_code == 200
    assert r_rb.json()["restored_count"] == 1
    assert (src_dir / "clip.mp4").is_file()
    assert not (dst_dir / "2025" / "20250110_tiger_bardiya.mp4").exists()
