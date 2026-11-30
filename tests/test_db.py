"""Tests for SQLite database schema, WAL mode, foreign keys, and FTS5."""

from __future__ import annotations

import sqlite3
from pathlib import Path
import pytest

from archive_org.db.connection import DatabaseManager
from archive_org.ingest.drive import register_or_get_drive


def test_db_initialization_and_pragmas(tmp_path: Path) -> None:
    db_file = tmp_path / "test_archive.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()

    conn = mgr.get_connection()
    try:
        # Check WAL mode
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal_mode.lower() == "wal"

        # Check foreign keys ON
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk == 1

        # Check table creation
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        assert "drives" in tables
        assert "asset_groups" in tables
        assert "assets" in tables
        assert "bursts" in tables
        assert "omni_tags" in tables
        assert "video_segments" in tables
        assert "rename_journal" in tables
        assert "assets_fts" in tables
    finally:
        conn.close()


def test_drive_registration(tmp_path: Path) -> None:
    db_file = tmp_path / "test_drives.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()

    with mgr.transaction() as conn:
        drive_id1 = register_or_get_drive(conn, tmp_path, label="DRIVE_ALPHA")
        assert drive_id1 > 0

        # Calling again with same label should return same ID and update last_scanned_at
        drive_id2 = register_or_get_drive(conn, tmp_path, label="DRIVE_ALPHA")
        assert drive_id1 == drive_id2


def test_fts5_virtual_table(tmp_path: Path) -> None:
    db_file = tmp_path / "test_fts.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()

    with mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO assets_fts (
                asset_id, original_folder_hint, species_common, visual_caption, audio_summary, speech_transcript
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (1, "Kenya/Maasai_Mara", "Cheetah", "Adult cheetah sprinting across the savannah", "Wind ambient", None),
        )

        cur = conn.cursor()
        cur.execute("SELECT asset_id, species_common FROM assets_fts WHERE assets_fts MATCH 'sprinting'")
        row = cur.fetchone()
        assert row is not None
        assert row[0] == 1
        assert row[1] == "Cheetah"
