"""Sanitization and destination path templating rules for media reorganization."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional


# Characters prohibited on Windows / NTFS file systems
INVALID_FS_CHARS = re.compile(r'[\\/:*?"<>|]')


def sanitize_path_segment(segment: Optional[str], fallback: str = "Unknown") -> str:
    """
    Sanitize a string for safe use as a directory or file name segment on Windows NTFS.
    Replaces spaces with underscores, removes forbidden characters, and trims dots/spaces.
    """
    if not segment or not str(segment).strip():
        return fallback

    # Replace forbidden characters with underscore
    cleaned = INVALID_FS_CHARS.sub("_", str(segment).strip())
    # Collapse multiple consecutive underscores or spaces
    cleaned = re.sub(r"[\s_]+", "_", cleaned)
    # Strip trailing forbidden/noise chars (dots, spaces, trailing underscores) while preserving leading underscore (e.g. _DSC1234)
    cleaned = cleaned.lstrip(". ").rstrip("._ ")

    return cleaned or fallback


def build_destination_path(
    target_root: Path,
    metadata: Dict[str, Any],
    file_stem: str,
    file_ext: str,
    pattern: Optional[str] = None,
) -> Path:
    """
    Construct the destination Path for an asset based on metadata and a template pattern.

    Supported template tokens:
      {category}       -> e.g. 'Mammals', 'Birds', 'Landscapes'
      {species}        -> e.g. 'Snow_Leopard', 'Bengal_Tiger'
      {YYYY}           -> 4-digit year, e.g. '2024'
      {MM}             -> 2-digit month, e.g. '05'
      {YYYY-MM}        -> Year-month, e.g. '2024-05'
      {YYYY-MM-DD}     -> Full date, e.g. '2024-05-12'
      {rating}         -> e.g. '5star', '4star', 'unrated'
      {stem}           -> original file stem
      {ext}            -> extension with leading dot, e.g. '.arw'

    Default pattern:
      {category}/{species}/{YYYY-MM}/{stem}{ext}
    """
    if not pattern:
        pattern = "{category}/{species}/{YYYY-MM}/{stem}{ext}"

    # Extract & sanitize tokens
    category = sanitize_path_segment(metadata.get("category"), fallback="Uncategorized").capitalize()
    species = sanitize_path_segment(metadata.get("species_common"), fallback="Unidentified")

    # Date parsing
    captured_at = metadata.get("captured_at_utc") or metadata.get("mtime_utc")
    dt = None
    if captured_at:
        try:
            clean_ts = str(captured_at).replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean_ts)
        except Exception:
            pass

    if dt:
        yyyy = f"{dt.year:04d}"
        mm = f"{dt.month:02d}"
        dd = f"{dt.day:02d}"
    else:
        yyyy = "Unknown_Year"
        mm = "00"
        dd = "00"

    yyyy_mm = f"{yyyy}-{mm}" if yyyy != "Unknown_Year" else "Unknown_Date"
    yyyy_mm_dd = f"{yyyy}-{mm}-{dd}" if yyyy != "Unknown_Year" else "Unknown_Date"
    yyyymmdd = f"{yyyy}{mm}{dd}" if yyyy != "Unknown_Year" else "UnknownDate"

    score = metadata.get("aesthetic_score") or 0
    rating = f"{int(round(score))}star" if score >= 1 else "unrated"

    ext_clean = file_ext.lower()
    if not ext_clean.startswith("."):
        ext_clean = f".{ext_clean}"

    stem_clean = sanitize_path_segment(file_stem, fallback="media")
    suggested_clean = sanitize_path_segment(metadata.get("suggested_filename"), fallback="") or stem_clean

    mapping = {
        "{category}": category,
        "{species}": species,
        "{species_common}": species,
        "{YYYY}": yyyy,
        "{MM}": mm,
        "{YYYY-MM}": yyyy_mm,
        "{YYYY-MM-DD}": yyyy_mm_dd,
        "{YYYYMMDD}": yyyymmdd,
        "{rating}": rating,
        "{stem}": stem_clean,
        "{suggested_filename}": suggested_clean,
        "{new_stem}": suggested_clean,
        "{ext}": ext_clean,
    }

    rel_pattern = pattern
    for token, val in mapping.items():
        rel_pattern = rel_pattern.replace(token, val)

    # Normalize path separators
    rel_norm = Path(rel_pattern.replace("\\", "/"))
    return (target_root / rel_norm).resolve()
