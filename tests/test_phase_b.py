import pytest
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

from archive_org.db.connection import DatabaseManager
from archive_org.config import AppConfig, DatabaseConfig
from archive_org.ingest.pipeline import IngestAgent, IngestStats
from archive_org.ingest.walker import DiscoveredFile


def test_sqlite_pragmas(tmp_path: Path):
    db_file = tmp_path / "test_pragmas.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("PRAGMA synchronous")
        sync_val = cur.fetchone()[0]
        # NORMAL is 1
        assert sync_val == 1

        cur.execute("PRAGMA temp_store")
        temp_store = cur.fetchone()[0]
        # MEMORY is 2
        assert temp_store == 2

        cur.execute("PRAGMA busy_timeout")
        busy_timeout = cur.fetchone()[0]
        assert busy_timeout == 30000

        cur.execute("PRAGMA cache_size")
        cache_size = cur.fetchone()[0]
        assert cache_size == -64000


def test_session_commit_and_rollback(tmp_path: Path):
    db_file = tmp_path / "test_session.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    now = "2026-11-22T10:00:00Z"
    # Test commit on clean exit
    with db_mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (label, volume_serial, first_scanned_at, last_scanned_at) VALUES (?, ?, ?, ?)",
            ("DRIVE_A", "SERIAL_1", now, now),
        )

    with db_mgr.session() as conn:
        row = conn.execute("SELECT label FROM drives WHERE volume_serial = ?", ("SERIAL_1",)).fetchone()
        assert row is not None
        assert row[0] == "DRIVE_A"

    # Test rollback on exception
    with pytest.raises(ValueError):
        with db_mgr.session() as conn:
            conn.execute(
                "INSERT INTO drives (label, volume_serial, first_scanned_at, last_scanned_at) VALUES (?, ?, ?, ?)",
                ("DRIVE_B", "SERIAL_2", now, now),
            )
            raise ValueError("Forced error")

    with db_mgr.session() as conn:
        row = conn.execute("SELECT label FROM drives WHERE volume_serial = ?", ("SERIAL_2",)).fetchone()
        assert row is None


def test_grouped_drives_metrics(tmp_path: Path):
    db_file = tmp_path / "test_drives_metrics.db"
    db_mgr = DatabaseManager(str(db_file))
    db_mgr.init_db()

    now = "2026-11-22T10:00:00Z"
    # Populate two drives and some assets
    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drives (id, label, volume_serial, first_scanned_at, last_scanned_at) VALUES (1, 'Drive_Alpha', 'VOL1', ?, ?)",
            (now, now),
        )
        cur.execute(
            "INSERT INTO drives (id, label, volume_serial, first_scanned_at, last_scanned_at) VALUES (2, 'Drive_Beta', 'VOL2', ?, ?)",
            (now, now),
        )
        cur.execute(
            "INSERT INTO drives (id, label, volume_serial, first_scanned_at, last_scanned_at) VALUES (3, 'Drive_Empty', 'VOL3', ?, ?)",
            (now, now),
        )

        # Drive 1: 3 assets (1 raw, 1 photo hero, 1 photo non-hero duplicate)
        cur.execute("""
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status, is_burst_hero)
            VALUES (1, 1, 'img1.arw', 'img1.arw', '.arw', 5000, '2026-11-22T10:00:00Z', 'raw_photo', 'ingested', 1)
        """)
        cur.execute("""
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status, is_burst_hero)
            VALUES (2, 1, 'img2.jpg', 'img2.jpg', '.jpg', 3000, '2026-11-22T10:00:00Z', 'photo', 'ingested', 1)
        """)
        cur.execute("""
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status, is_burst_hero, is_duplicate_of_asset_id)
            VALUES (3, 1, 'img3.jpg', 'img3.jpg', '.jpg', 3000, '2026-11-22T10:00:00Z', 'photo', 'ingested', 0, 2)
        """)

        # Burst for Drive 1
        cur.execute("INSERT INTO bursts (id, drive_id, hero_asset_id, asset_count) VALUES (1, 1, 2, 2)")

        # Drive 2: 1 video
        cur.execute("""
            INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, media_type, ingest_status, is_burst_hero, has_audio)
            VALUES (4, 2, 'clip.mp4', 'clip.mp4', '.mp4', 10000, '2026-11-22T10:00:00Z', 'video', 'ingested', 0, 1)
        """)

    # Test the grouped query
    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT 
                d.id, d.label, d.volume_serial, d.mount_point_last, d.first_scanned_at, d.last_scanned_at,
                COUNT(a.id) as total_assets,
                COALESCE(SUM(a.file_size), 0) as total_bytes,
                SUM(CASE WHEN a.media_type = 'raw_photo' THEN 1 ELSE 0 END) as raw_count,
                SUM(CASE WHEN a.media_type = 'photo' THEN 1 ELSE 0 END) as photo_count,
                SUM(CASE WHEN a.media_type = 'video' THEN 1 ELSE 0 END) as video_count,
                SUM(CASE WHEN a.is_duplicate_of_asset_id IS NOT NULL THEN 1 ELSE 0 END) as duplicate_count,
                COALESCE(SUM(CASE WHEN a.is_duplicate_of_asset_id IS NOT NULL THEN a.file_size ELSE 0 END), 0) as duplicate_bytes,
                SUM(CASE WHEN a.is_burst_hero = 1 THEN 1 ELSE 0 END) as hero_count,
                COALESCE(b.bursts_count, 0) as bursts_count
            FROM drives d
            LEFT JOIN assets a ON d.id = a.drive_id AND a.ingest_status = 'ingested'
            LEFT JOIN (SELECT drive_id, COUNT(*) as bursts_count FROM bursts GROUP BY drive_id) b ON d.id = b.drive_id
            GROUP BY d.id
            ORDER BY d.id ASC
            """
        )
        rows = cur.fetchall()
        assert len(rows) == 3

        # Drive 1
        d1 = rows[0]
        assert d1["label"] == "Drive_Alpha"
        assert d1["total_assets"] == 3
        assert d1["total_bytes"] == 11000
        assert d1["raw_count"] == 1
        assert d1["photo_count"] == 2
        assert d1["duplicate_count"] == 1
        assert d1["duplicate_bytes"] == 3000
        assert d1["hero_count"] == 2
        assert d1["bursts_count"] == 1

        # Drive 2
        d2 = rows[1]
        assert d2["label"] == "Drive_Beta"
        assert d2["total_assets"] == 1
        assert d2["video_count"] == 1
        assert d2["bursts_count"] == 0

        # Drive 3 (Empty)
        d3 = rows[2]
        assert d3["label"] == "Drive_Empty"
        assert d3["total_assets"] == 0
        assert d3["total_bytes"] == 0
        assert d3["bursts_count"] == 0


def test_decoupled_ingest_pipeline(tmp_path: Path):
    db_file = tmp_path / "test_decoupled.db"
    config = AppConfig()
    config.database.path = str(db_file)
    db_mgr = DatabaseManager(str(db_file))
    agent = IngestAgent(db_mgr, config)
    agent.db_manager.init_db()

    # Create dummy drive
    now = "2026-11-22T10:00:00Z"
    with agent.db_manager.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, first_scanned_at, last_scanned_at) VALUES (1, 'TestDrive', 'SERIAL_DEC', ?, ?)",
            (now, now),
        )

    # Create a small sample image file
    sample_dir = tmp_path / "media"
    sample_dir.mkdir()
    sample_file = sample_dir / "test.jpg"
    # Write a small valid JPEG or text (since it's a test, 100 bytes)
    sample_file.write_bytes(b"\xFF\xD8\xFF\xE0\x00\x10JFIF" + b"\x00" * 100)

    df = DiscoveredFile(
        abs_path=sample_file,
        rel_path="test.jpg",
        file_name="test.jpg",
        ext=".jpg",
        stem="test",
        parent_rel_dir="",
        media_type="photo",
        file_size=len(sample_file.read_bytes()),
        mtime_utc="2026-11-22T10:00:00Z",
        original_folder_hint="",
    )

    mock_exif = MagicMock()
    mock_exif.batch_get_metadata.return_value = {}
    stats = IngestStats()

    # Run batch preparation decoupled from commit
    prepared = agent._prepare_single_file(df, mock_exif, {}, stats)
    assert prepared is not None
    assert len(prepared["file_hash"]) == 64

    # Run batch commit
    agent._process_batch(1, [df], mock_exif, stats)

    # Verify asset is inserted in DB
    with agent.db_manager.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT id, rel_path, ingest_status, blake3_hash FROM assets WHERE drive_id = 1")
        row = cur.fetchone()
        assert row is not None
        assert row["rel_path"] == "test.jpg"
        assert row["ingest_status"] == "ingested"
        assert row["blake3_hash"] == prepared["file_hash"]
