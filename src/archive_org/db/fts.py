"""SQLite FTS5 query sanitization and helper utilities."""

from __future__ import annotations

import re
from typing import Optional


def sanitize_fts5_query(raw_query: Optional[str]) -> str:
    """
    Sanitize an untrusted user search query into a safe SQLite FTS5 MATCH expression.

    SQLite FTS5 treats special operators such as `-` (NOT), `*`, `^`, `:`, `"`, `(`, `)`,
    and boolean keywords `AND`, `OR`, `NOT`, `NEAR` as syntax tokens. If a user queries
    common photography strings like '70-200mm', 'f/2.8', or quotes, SQLite throws a syntax error.

    This function extracts alphanumeric word tokens and quotes each token with a trailing
    prefix wildcard ('"token"*'), ensuring 100% valid FTS5 syntax and flexible partial matching.
    Returns an empty string if no alphanumeric tokens are found.
    """
    if not raw_query:
        return ""

    # Match contiguous word characters (letters, numbers, underscores in any unicode script)
    tokens = re.findall(r"\w+", raw_query.strip(), re.UNICODE)
    if not tokens:
        return ""

    # Quote each token and add prefix matching wildcard
    safe_terms = [f'"{token}"*' for token in tokens]
    return " ".join(safe_terms)
