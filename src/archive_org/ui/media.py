"""Cached thumbnail and preview generation, video streaming, and OS file reveal."""

from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from typing import Optional, Tuple

from PIL import Image, ImageOps

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.exif import ExifBatchProcessor

PLACEHOLDER_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="480" height="320" viewBox="0 0 480 320">
  <rect width="480" height="320" fill="#16191F"/>
  <circle cx="240" cy="140" r="36" fill="#242933"/>
  <path d="M228 130 L252 130 L252 150 L228 150 Z" stroke="#8E96A4" stroke-width="2" fill="none"/>
  <circle cx="240" cy="140" r="4" fill="#8E96A4"/>
  <text x="240" y="200" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="14" fill="#8E96A4" text-anchor="middle" font-weight="500">Preview Unavailable (Drive Offline)</text>
</svg>"""


class MediaManager:
    """Handles read-only thumbnail caching and media inspection."""

    def __init__(self, db_manager: DatabaseManager, config: AppConfig) -> None:
        self.db_manager = db_manager
        self.config = config
        if config.database.cache_dir and config.database.cache_dir != "data/cache":
            self.thumb_dir = (Path(config.database.cache_dir) / "thumb_cache").resolve()
        else:
            self.thumb_dir = Path("data/thumb_cache").resolve()
        self.thumb_dir.mkdir(parents=True, exist_ok=True)

    def _get_asset_record(self, asset_id: int) -> Optional[sqlite3.Row]:
        """Fetch asset and drive info by ID."""
        with self.db_manager.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT a.id, a.drive_id, a.rel_path, a.file_name, a.media_type,
                       d.label as drive_label, d.mount_point_last
                FROM assets a
                JOIN drives d ON a.drive_id = d.id
                WHERE a.id = ?
                """,
                (asset_id,),
            )
            return cur.fetchone()

    def resolve_asset_abs_path(self, asset_id: int) -> Tuple[Optional[Path], Optional[str]]:
        """
        Resolve the current absolute path on disk for an asset. Returns (path, media_type).
        Enforces strict path containment within the drive mount root to prevent traversal.
        """
        row = self._get_asset_record(asset_id)
        if not row:
            return None, None
        mount_last = row["mount_point_last"]
        if not mount_last:
            return None, row["media_type"]

        try:
            mount_path = Path(mount_last).resolve()
            # Clean and normalize rel_path to strip any leading slashes or Windows drive specifiers
            clean_rel = str(row["rel_path"]).replace("\\", "/")
            while clean_rel.startswith("/"):
                clean_rel = clean_rel[1:]

            candidate_path = (mount_path / clean_rel).resolve()

            # Strict containment check: candidate_path must reside inside mount_path
            try:
                candidate_path.relative_to(mount_path)
            except ValueError:
                # Target path escaped drive mount boundary
                return None, row["media_type"]

            return candidate_path, row["media_type"]
        except Exception:
            return None, row["media_type"]

    def get_or_generate_thumbnail(self, asset_id: int) -> Tuple[Optional[Path], bool]:
        """
        Get or generate 480px JPEG thumbnail.
        Returns (path_to_jpg, is_cached_or_generated).
        If drive is offline and no cache exists, returns (None, False).
        """
        cache_path = (self.thumb_dir / f"{asset_id}.jpg").resolve()
        try:
            cache_path.relative_to(self.thumb_dir)
        except ValueError:
            return None, False

        if cache_path.is_file() and cache_path.stat().st_size > 0:
            return cache_path, True

        abs_path, media_type = self.resolve_asset_abs_path(asset_id)
        if not abs_path or not abs_path.is_file():
            return None, False

        # Generate thumbnail safely without modifying source file
        try:
            if media_type == "raw_photo":
                with ExifBatchProcessor() as ep:
                    raw_bytes = ep.extract_embedded_preview(abs_path)
                if raw_bytes:
                    img = Image.open(io.BytesIO(raw_bytes))
                    img = ImageOps.exif_transpose(img)
                    img.thumbnail((480, 480))
                    img.convert("RGB").save(cache_path, "JPEG", quality=85)
                    return cache_path, True

            elif media_type == "photo":
                with Image.open(abs_path) as img:
                    img = ImageOps.exif_transpose(img)
                    img.thumbnail((480, 480))
                    img.convert("RGB").save(cache_path, "JPEG", quality=85)
                    return cache_path, True

            elif media_type == "video":
                ffmpeg_bin = shutil.which("ffmpeg")
                if ffmpeg_bin:
                    # Try 1s mark first, then 0s
                    for ss in ("00:00:01", "00:00:00"):
                        cmd = [
                            ffmpeg_bin,
                            "-ss",
                            ss,
                            "-i",
                            str(abs_path),
                            "-frames:v",
                            "1",
                            "-vf",
                            "scale=480:-2",
                            "-q:v",
                            "3",
                            "-y",
                            str(cache_path),
                        ]
                        res = subprocess.run(
                            cmd,
                            capture_output=True,
                            timeout=10,
                            check=False,
                            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                        )
                        if cache_path.is_file() and cache_path.stat().st_size > 0:
                            return cache_path, True

        except Exception:
            pass

        return None, False

    def get_or_generate_preview(self, asset_id: int) -> Tuple[Optional[Path], bool]:
        """
        Get or generate 1600px JPEG preview for photo lightbox.
        Returns (path_to_jpg, is_cached_or_generated).
        """
        cache_path = (self.thumb_dir / f"{asset_id}_prev.jpg").resolve()
        try:
            cache_path.relative_to(self.thumb_dir)
        except ValueError:
            return None, False

        if cache_path.is_file() and cache_path.stat().st_size > 0:
            return cache_path, True

        abs_path, media_type = self.resolve_asset_abs_path(asset_id)
        if not abs_path or not abs_path.is_file():
            # Fall back to 480px thumb if available
            thumb_path, found = self.get_or_generate_thumbnail(asset_id)
            return thumb_path, found

        try:
            if media_type == "raw_photo":
                with ExifBatchProcessor() as ep:
                    raw_bytes = ep.extract_embedded_preview(abs_path)
                if raw_bytes:
                    img = Image.open(io.BytesIO(raw_bytes))
                    img = ImageOps.exif_transpose(img)
                    img.thumbnail((1600, 1600))
                    img.convert("RGB").save(cache_path, "JPEG", quality=88)
                    return cache_path, True

            elif media_type == "photo":
                with Image.open(abs_path) as img:
                    img = ImageOps.exif_transpose(img)
                    img.thumbnail((1600, 1600))
                    img.convert("RGB").save(cache_path, "JPEG", quality=88)
                    return cache_path, True
        except Exception:
            pass

        # Fall back to 480px thumbnail
        return self.get_or_generate_thumbnail(asset_id)

    def reveal_in_explorer(self, asset_id: int) -> Tuple[bool, str]:
        """Open Windows File Explorer and highlight the file."""
        abs_path, _ = self.resolve_asset_abs_path(asset_id)
        if not abs_path or not abs_path.exists():
            return False, f"File not accessible on disk (drive unmounted or path changed): {abs_path}"

        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", f"/select,{str(abs_path)}"])
            else:
                subprocess.Popen(["xdg-open", str(abs_path.parent)])
            return True, str(abs_path)
        except Exception as e:
            return False, f"Failed to reveal in explorer: {e}"
