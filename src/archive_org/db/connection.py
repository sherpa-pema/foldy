"""SQLite database connection and schema management with WAL mode and foreign keys."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Generator, Optional


class DatabaseManager:
    """Manages SQLite connections, pragmas, schema initialization, and transactions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def get_connection(self) -> sqlite3.Connection:
        """Create and configure a new SQLite connection with WAL mode and foreign keys."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES,
        )
        conn.row_factory = sqlite3.Row
        
        # Configure crucial pragmas
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -64000;")
        conn.execute("PRAGMA mmap_size = 268435456;")
        return conn

    @contextmanager
    def session(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager providing an auto-closing read/write SQLite connection with auto-commit."""
        conn = self.get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self, schema_path: Optional[str | Path] = None) -> None:
        """Initialize database schema from schema.sql."""
        if schema_path is None:
            schema_path = Path(__file__).parent / "schema.sql"
        else:
            schema_path = Path(schema_path)

        with open(schema_path, "r", encoding="utf-8") as f:
            schema_sql = f.read()

        with self.session() as conn:
            conn.executescript(schema_sql)
            # Safe idempotent migration for schema additions
            cur = conn.cursor()
            cur.execute("PRAGMA table_info(assets);")
            asset_cols = {row["name"] for row in cur.fetchall()}
            if "file_created_at_utc" not in asset_cols:
                conn.execute("ALTER TABLE assets ADD COLUMN file_created_at_utc TEXT;")
            if "custom_filename_stem" not in asset_cols:
                conn.execute("ALTER TABLE assets ADD COLUMN custom_filename_stem TEXT;")

            cur.execute("PRAGMA table_info(omni_tags);")
            tag_cols = {row["name"] for row in cur.fetchall()}
            if "suggested_filename" not in tag_cols:
                conn.execute("ALTER TABLE omni_tags ADD COLUMN suggested_filename TEXT;")

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager providing a transactional connection with auto-commit/rollback."""
        conn = self.get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def get_db(db_path: str | Path = "data/chungba_archive.db") -> DatabaseManager:
    """Convenience factory for DatabaseManager."""
    return DatabaseManager(db_path)
