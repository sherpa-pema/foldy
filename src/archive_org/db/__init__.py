"""Database connection and initialization module."""

from .connection import DatabaseManager, get_db
from .fts import sanitize_fts5_query

__all__ = ["DatabaseManager", "get_db", "sanitize_fts5_query"]
