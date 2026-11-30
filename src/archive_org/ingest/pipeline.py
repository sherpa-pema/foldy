"""Resumable IngestAgent pipeline and orchestrator."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from typing import Callable, Dict, List, Optional

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.burst import cluster_and_score_bursts
from archive_org.ingest.drive import register_or_get_drive
from archive_org.ingest.exif import (
    ExifBatchProcessor,
    compute_preview_metrics,
    extract_image_dimensions,
    ParsedExif,
)
from archive_org.ingest.hasher import compute_blake3_hash
from archive_org.ingest.probe import probe_video_audio
from archive_org.ingest.walker import DiscoveredFile, walk_media_files


@dataclass
class IngestStats:
    total_scanned: int = 0
    already_ingested_skipped: int = 0
    newly_ingested: int = 0
    errors: int = 0
    raw_count: int = 0
    photo_count: int = 0
    video_count: int = 0
    sidecar_count: int = 0
    duplicates_detected: int = 0
    bursts_detected: int = 0
    heroes_elected: int = 0
    total_bytes: int = 0


class IngestAgent:
    """Orchestrates read-only media ingest, hashing, metadata extraction, and burst clustering."""

    def __init__(self, db_manager: DatabaseManager, config: AppConfig) -> None:
        self.db_manager = db_manager
        self.config = config

    def ingest_drive(
        self,
        scan_path: str | Path,
        drive_label: str,
        limit: Optional[int] = None,
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> IngestStats:
        """
        Execute strictly read-only ingest on the given directory.
        Never touches, renames, modifies, or deletes source files.
        Resumes seamlessly if interrupted.
        """
        resolved_scan_path = Path(scan_path).resolve()
        if not resolved_scan_path.exists():
            raise FileNotFoundError(f"Scan path does not exist: {scan_path}")

        # Ensure database schema is initialized
        self.db_manager.init_db()

        stats = IngestStats()

        with self.db_manager.transaction() as conn:
            drive_id = register_or_get_drive(conn, resolved_scan_path, drive_label)

        # Batch buffer for discovered files
        batch: List[DiscoveredFile] = []
        batch_size = self.config.database.batch_commit_size

        with ExifBatchProcessor() as exif_processor:
            for discovered in walk_media_files(resolved_scan_path, self.config, limit=limit):
                if cancel_event and cancel_event.is_set():
                    break
                stats.total_scanned += 1
                batch.append(discovered)

                if len(batch) >= batch_size:
                    self._process_batch(drive_id, batch, exif_processor, stats, progress_callback, cancel_event)
                    batch.clear()

            if batch and not (cancel_event and cancel_event.is_set()):
                self._process_batch(drive_id, batch, exif_processor, stats, progress_callback, cancel_event)
                batch.clear()

        # Run burst clustering across all ingested photos on this drive unless cancelled
        if not (cancel_event and cancel_event.is_set()):
            with self.db_manager.transaction() as conn:
                burst_count = cluster_and_score_bursts(conn, drive_id, self.config)
                stats.bursts_detected = burst_count

                # Count hero assets
                cur = conn.cursor()
                cur.execute(
                    "SELECT COUNT(*) FROM assets WHERE drive_id = ? AND is_burst_hero = 1",
                    (drive_id,),
                )
                row = cur.fetchone()
                if row:
                    stats.heroes_elected = row[0]

        return stats

    def _process_batch(
        self,
        drive_id: int,
        batch: List[DiscoveredFile],
        exif_processor: ExifBatchProcessor,
        stats: IngestStats,
        progress_callback: Optional[Callable[[str, int, int], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> None:
        """Process and commit a batch of discovered files, decoupling heavy I/O from SQLite locks."""
        # 1. Quick read check using a non-blocking read connection
        files_to_exif: List[Path] = []
        files_to_process: List[DiscoveredFile] = []

        with self.db_manager.session() as conn:
            cur = conn.cursor()
            for f in batch:
                if cancel_event and cancel_event.is_set():
                    break
                stats.total_bytes += f.file_size
                # Check if file is already ingested with matching mtime and size
                cur.execute(
                    """
                    SELECT id, file_size, mtime_utc, ingest_status
                    FROM assets
                    WHERE drive_id = ? AND rel_path = ?
                    """,
                    (drive_id, f.rel_path),
                )
                existing = cur.fetchone()
                if (
                    existing
                    and existing["file_size"] == f.file_size
                    and existing["mtime_utc"] == f.mtime_utc
                    and existing["ingest_status"] == "ingested"
                ):
                    stats.already_ingested_skipped += 1
                    if f.media_type == "raw_photo":
                        stats.raw_count += 1
                    elif f.media_type == "photo":
                        stats.photo_count += 1
                    elif f.media_type == "video":
                        stats.video_count += 1
                    elif f.media_type == "sidecar":
                        stats.sidecar_count += 1
                    continue

                files_to_process.append(f)
                if f.media_type in ("raw_photo", "photo"):
                    files_to_exif.append(f.abs_path)

        if not files_to_process:
            if progress_callback and batch:
                progress_callback(batch[-1].file_name, stats.total_scanned, stats.newly_ingested)
            return

        # 2. Heavy CPU & Disk I/O (BLAKE3 hashing, EXIF batching, video probing, preview metrics)
        # Executed completely OUTSIDE any SQLite write transaction
        exif_map: Dict[str, ParsedExif] = {}
        if files_to_exif:
            exif_map = exif_processor.batch_get_metadata(files_to_exif)

        base_scanned = max(0, stats.total_scanned - len(files_to_process))
        prepared_items: List[Dict[str, Any]] = []
        for idx, f in enumerate(files_to_process, start=1):
            if cancel_event and cancel_event.is_set():
                break
            try:
                item_data = self._prepare_single_file(f, exif_processor, exif_map, stats)
                prepared_items.append({"file": f, "data": item_data, "error": None})
            except Exception as err:
                prepared_items.append({"file": f, "data": None, "error": str(err)})
            if progress_callback:
                progress_callback(f.file_name, base_scanned + idx, stats.newly_ingested)

        # 3. Short, atomic write transaction (pure SQL commit, executes in milliseconds)
        with self.db_manager.transaction() as conn:
            cur = conn.cursor()
            for item in prepared_items:
                if cancel_event and cancel_event.is_set():
                    break
                f = item["file"]
                if item["error"]:
                    stats.errors += 1
                    self._record_file_error(conn, cur, drive_id, f, item["error"])
                else:
                    self._commit_single_file(conn, cur, drive_id, f, item["data"], stats)
                    stats.newly_ingested += 1

        if progress_callback and prepared_items:
            progress_callback(prepared_items[-1]["file"].file_name, stats.total_scanned, stats.newly_ingested)

    def _prepare_single_file(
        self,
        f: DiscoveredFile,
        exif_processor: ExifBatchProcessor,
        exif_map: Dict[str, ParsedExif],
        stats: IngestStats,
    ) -> Dict[str, Any]:
        """Compute BLAKE3 hash, preview metrics, and video probe OUTSIDE the database transaction."""
        file_hash = compute_blake3_hash(f.abs_path)
        exif = exif_map.get(str(f.abs_path.resolve()), ParsedExif())
        phash_val: Optional[str] = None
        sharpness_val: Optional[float] = None

        duration_sec = None
        width = None
        height = None
        fps = None
        video_codec = None
        has_audio = 0
        audio_codec = None
        audio_sample_rate = None
        audio_channels = None
        is_high_fps = 0
        omni_tag_status = "pending"

        if f.media_type == "raw_photo":
            stats.raw_count += 1
            width = exif.image_width
            height = exif.image_height
            preview_bytes = exif_processor.extract_embedded_preview(f.abs_path)
            if preview_bytes:
                phash_val, sharpness_val = compute_preview_metrics(image_bytes=preview_bytes)
                if width is None or height is None:
                    width, height = extract_image_dimensions(image_bytes=preview_bytes)

        elif f.media_type == "photo":
            stats.photo_count += 1
            width = exif.image_width
            height = exif.image_height
            phash_val, sharpness_val = compute_preview_metrics(image_path=f.abs_path)
            if width is None or height is None:
                width, height = extract_image_dimensions(image_path=f.abs_path)

        elif f.media_type == "video":
            stats.video_count += 1
            probe = probe_video_audio(f.abs_path)
            duration_sec = probe.duration_sec
            width = probe.width
            height = probe.height
            fps = probe.fps
            video_codec = probe.video_codec
            has_audio = 1 if probe.has_audio else 0
            audio_codec = probe.audio_codec
            audio_sample_rate = probe.audio_sample_rate
            audio_channels = probe.audio_channels
            is_high_fps = 1 if probe.is_high_fps else 0

        elif f.media_type == "sidecar":
            stats.sidecar_count += 1
            omni_tag_status = "skipped_non_hero"

        return {
            "file_hash": file_hash,
            "file_created_at_utc": f.file_created_at_utc,
            "exif": exif,
            "phash_val": phash_val,
            "sharpness_val": sharpness_val,
            "duration_sec": duration_sec,
            "width": width,
            "height": height,
            "fps": fps,
            "video_codec": video_codec,
            "has_audio": has_audio,
            "audio_codec": audio_codec,
            "audio_sample_rate": audio_sample_rate,
            "audio_channels": audio_channels,
            "is_high_fps": is_high_fps,
            "omni_tag_status": omni_tag_status,
        }

    def _commit_single_file(
        self,
        conn: sqlite3.Connection,
        cur: sqlite3.Cursor,
        drive_id: int,
        f: DiscoveredFile,
        data: Dict[str, Any],
        stats: IngestStats,
    ) -> None:
        """Insert or update asset record using precomputed data inside a short write transaction."""
        # 1. Ensure asset_groups record exists using RETURNING id
        cur.execute(
            """
            INSERT INTO asset_groups (drive_id, parent_rel_dir, file_stem)
            VALUES (?, ?, ?)
            ON CONFLICT(drive_id, parent_rel_dir, file_stem) DO UPDATE SET file_stem = file_stem
            RETURNING id
            """,
            (drive_id, f.parent_rel_dir, f.stem),
        )
        group_row = cur.fetchone()
        group_id = group_row["id"] if group_row else None

        # 2. Check Deduplication against existing records
        file_hash = data["file_hash"]
        cur.execute(
            """
            SELECT id FROM assets 
            WHERE blake3_hash = ? AND NOT (drive_id = ? AND rel_path = ?)
            ORDER BY id ASC
            LIMIT 1
            """,
            (file_hash, drive_id, f.rel_path),
        )
        dup_row = cur.fetchone()

        canonical_dup_id = None
        omni_tag_status = data["omni_tag_status"]
        if dup_row:
            canonical_dup_id = dup_row["id"]
            omni_tag_status = "skipped_duplicate"
            stats.duplicates_detected += 1

        exif = data["exif"]

        # 3. Insert or Replace Asset Record
        cur.execute(
            """
            INSERT INTO assets (
                drive_id, group_id, rel_path, file_name, ext, media_type,
                file_size, mtime_utc, file_created_at_utc, blake3_hash, is_duplicate_of_asset_id,
                captured_at_utc, camera_make, camera_model, lens_model, focal_length_mm,
                iso, shutter_speed, aperture, gps_lat, gps_lon, existing_rating,
                existing_keywords_json, original_folder_hint,
                duration_sec, width, height, fps, video_codec, has_audio,
                audio_codec, audio_sample_rate, audio_channels, is_high_fps,
                phash, sharpness_score, ingest_status, omni_tag_status, error_message
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, 'ingested', ?, NULL
            )
            ON CONFLICT(drive_id, rel_path) DO UPDATE SET
                group_id = excluded.group_id,
                file_size = excluded.file_size,
                mtime_utc = excluded.mtime_utc,
                file_created_at_utc = COALESCE(excluded.file_created_at_utc, assets.file_created_at_utc),
                blake3_hash = excluded.blake3_hash,
                is_duplicate_of_asset_id = excluded.is_duplicate_of_asset_id,
                captured_at_utc = excluded.captured_at_utc,
                camera_make = excluded.camera_make,
                camera_model = excluded.camera_model,
                lens_model = excluded.lens_model,
                focal_length_mm = excluded.focal_length_mm,
                iso = excluded.iso,
                shutter_speed = excluded.shutter_speed,
                aperture = excluded.aperture,
                gps_lat = excluded.gps_lat,
                gps_lon = excluded.gps_lon,
                existing_rating = excluded.existing_rating,
                existing_keywords_json = excluded.existing_keywords_json,
                original_folder_hint = excluded.original_folder_hint,
                duration_sec = excluded.duration_sec,
                width = excluded.width,
                height = excluded.height,
                fps = excluded.fps,
                video_codec = excluded.video_codec,
                has_audio = excluded.has_audio,
                audio_codec = excluded.audio_codec,
                audio_sample_rate = excluded.audio_sample_rate,
                audio_channels = excluded.audio_channels,
                is_high_fps = excluded.is_high_fps,
                phash = excluded.phash,
                sharpness_score = excluded.sharpness_score,
                ingest_status = 'ingested',
                omni_tag_status = excluded.omni_tag_status,
                error_message = NULL
            """,
            (
                drive_id, group_id, f.rel_path, f.file_name, f.ext, f.media_type,
                f.file_size, f.mtime_utc, data.get("file_created_at_utc"), file_hash, canonical_dup_id,
                exif.captured_at_utc, exif.camera_make, exif.camera_model, exif.lens_model, exif.focal_length_mm,
                exif.iso, exif.shutter_speed, exif.aperture, exif.gps_lat, exif.gps_lon, exif.existing_rating,
                exif.existing_keywords_json, f.original_folder_hint,
                data["duration_sec"], data["width"], data["height"], data["fps"], data["video_codec"], data["has_audio"],
                data["audio_codec"], data["audio_sample_rate"], data["audio_channels"], data["is_high_fps"],
                data["phash_val"], data["sharpness_val"], omni_tag_status,
            ),
        )

    def _record_file_error(
        self,
        conn: sqlite3.Connection,
        cur: sqlite3.Cursor,
        drive_id: int,
        f: DiscoveredFile,
        error_msg: str,
    ) -> None:
        """Insert or update asset record indicating an error during ingestion."""
        cur.execute(
            """
            INSERT INTO assets (
                drive_id, rel_path, file_name, ext, media_type,
                file_size, mtime_utc, ingest_status, omni_tag_status, error_message
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, 'error', 'error', ?
            )
            ON CONFLICT(drive_id, rel_path) DO UPDATE SET
                file_size = excluded.file_size,
                mtime_utc = excluded.mtime_utc,
                ingest_status = 'error',
                omni_tag_status = 'error',
                error_message = excluded.error_message
            """,
            (
                drive_id, f.rel_path, f.file_name, f.ext, f.media_type,
                f.file_size, f.mtime_utc, error_msg,
            ),
        )
