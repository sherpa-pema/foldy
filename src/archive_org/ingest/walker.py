"""Safe recursive file walker, filtering, and RAW+JPEG+Sidecar stem grouping."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, List, Optional, Set

from archive_org.config import AppConfig


@dataclass
class DiscoveredFile:
    abs_path: Path
    rel_path: str  # POSIX normalized, e.g. "2024/Kenya/_DSC1234.ARW"
    file_name: str
    ext: str  # Lowercase with leading dot, e.g. ".arw"
    stem: str  # Normalized stem, e.g. "_DSC1234"
    parent_rel_dir: str  # POSIX normalized parent dir, e.g. "2024/Kenya" or ""
    media_type: str  # 'raw_photo', 'photo', 'video', 'sidecar'
    file_size: int
    mtime_utc: str
    original_folder_hint: str  # e.g. "2024/Kenya" or "Serengeti/Lions"
    file_created_at_utc: Optional[str] = None


def normalize_stem(file_name: str, config: AppConfig) -> tuple[str, str]:
    """
    Extract normalized stem and extension.
    Handles sidecars like '_DSC1234.ARW.xmp' by identifying '_DSC1234' as the group stem.
    Returns (stem, ext).
    """
    path = Path(file_name)
    ext = path.suffix.lower()
    stem = path.stem

    # Check for compound extensions like image.arw.xmp
    if ext == ".xmp":
        inner_path = Path(stem)
        inner_ext = inner_path.suffix.lower()
        if inner_ext in config.media_extensions.all_supported_extensions():
            stem = inner_path.stem

    return stem, ext


def compute_folder_hint(rel_parent: Path) -> str:
    """Generate parent + grandparent folder hint for VLM context."""
    parts = rel_parent.parts
    if not parts or parts == (".",):
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{parts[-2]}/{parts[-1]}"


def walk_media_files(
    root_dir: str | Path,
    config: AppConfig,
    limit: Optional[int] = None,
) -> Generator[DiscoveredFile, None, None]:
    """
    Recursively and safely scan root_dir for supported media files.
    Skips ignored system/junk directories and macOS dot-underscore (AppleDouble) files.
    Yields DiscoveredFile objects.
    """
    root = Path(root_dir).resolve()
    skip_dir_set: Set[str] = set(config.skip_directories)
    count = 0

    for dirpath, dirnames, filenames in os.walk(root):
        # Prune ignored directories in-place
        dirnames[:] = [
            d for d in dirnames
            if d not in skip_dir_set and not d.startswith("$")
        ]

        current_path = Path(dirpath)
        try:
            rel_dir = current_path.relative_to(root)
        except ValueError:
            rel_dir = Path(".")

        folder_hint = compute_folder_hint(rel_dir)
        parent_rel_str = "" if rel_dir == Path(".") else rel_dir.as_posix()

        # Sort filenames for deterministic traversal
        filenames.sort()

        for fname in filenames:
            # Skip macOS AppleDouble resource forks and hidden files
            if fname.startswith("._") or fname.startswith(".~"):
                continue

            fpath = current_path / fname
            stem, ext = normalize_stem(fname, config)
            media_type = config.media_extensions.get_media_type(ext)
            if not media_type:
                continue

            try:
                stat = fpath.stat()
            except (OSError, PermissionError):
                continue

            mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
            ctime_ts = getattr(stat, "st_birthtime", stat.st_ctime)
            created_at = datetime.fromtimestamp(ctime_ts, tz=timezone.utc).isoformat()
            rel_file_path = (rel_dir / fname).as_posix() if rel_dir != Path(".") else fname

            yield DiscoveredFile(
                abs_path=fpath,
                rel_path=rel_file_path,
                file_name=fname,
                ext=ext,
                stem=stem,
                parent_rel_dir=parent_rel_str,
                media_type=media_type,
                file_size=stat.st_size,
                mtime_utc=mtime,
                file_created_at_utc=created_at,
                original_folder_hint=folder_hint,
            )

            count += 1
            if limit is not None and count >= limit:
                return


def count_media_files(
    root_dir: str | Path,
    config: AppConfig,
    limit: Optional[int] = None,
) -> int:
    """
    Rapidly count supported media files in root_dir without hashing or reading metadata.
    Stops immediately if limit is reached.
    """
    root = Path(root_dir).resolve()
    if not root.exists() or not root.is_dir():
        return 0

    skip_dir_set: Set[str] = set(config.skip_directories)
    count = 0

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames
            if d not in skip_dir_set and not d.startswith("$")
        ]

        for fname in filenames:
            if fname.startswith("._") or fname.startswith(".~"):
                continue

            _, ext = normalize_stem(fname, config)
            if config.media_extensions.get_media_type(ext):
                count += 1
                if limit is not None and count >= limit:
                    return count

    return count

