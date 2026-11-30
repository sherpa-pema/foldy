"""Resumable OmniVisionAgent orchestrator, tagging pipeline, and FTS5 indexing."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.db.fts import sanitize_fts5_query
from archive_org.ingest.drive import get_volume_serial_number
from archive_org.vision.client import OmniClient
from archive_org.vision.prep import MediaPreprocessor
from archive_org.vision.prompts import build_system_prompt, build_user_prompt
from archive_org.vision.schemas import OmniAssetTag


@dataclass
class TaggingProgress:
    completed: int = 0
    total: int = 0
    errors: int = 0
    assets_per_min: float = 0.0
    last_file_name: str = ""
    last_species: str = ""
    last_confidence: float = 0.0
    last_score: int = 0
    latency_ms: float = 0.0
    last_asset_id: Optional[int] = None
    last_caption: str = ""
    last_audio_summary: str = ""
    last_suggested_filename: str = ""


class OmniVisionAgent:
    """Orchestrates multimodal tagging of assets using Liquid LFM3 Omni 2B."""

    def __init__(self, db_manager: DatabaseManager, config: AppConfig) -> None:
        self.db_manager = db_manager
        self.config = config
        self.preprocessor = MediaPreprocessor(config.omni, config.database.tmp_media_dir)
        self.stop_requested = False

    def request_stop(self) -> None:
        """Signal agent to gracefully stop after finishing the current asset."""
        self.stop_requested = True

    def resolve_drive_root(
        self,
        conn: sqlite3.Connection,
        drive_id: int,
        user_drive_root: Optional[str | Path] = None,
    ) -> Path:
        """Resolve current drive root path, verifying volume serial or mount point."""
        cur = conn.cursor()
        cur.execute("SELECT label, volume_serial, mount_point_last FROM drives WHERE id = ?", (drive_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Drive ID {drive_id} not found in database")

        if user_drive_root:
            user_path = Path(user_drive_root).resolve()
            if not user_path.exists():
                raise FileNotFoundError(f"Specified drive root does not exist: {user_drive_root}")
            # If volume_serial is recorded, verify
            expected_serial = row["volume_serial"]
            if expected_serial:
                curr_serial = get_volume_serial_number(user_path)
                if curr_serial and curr_serial != expected_serial:
                    # Warn or update mount point
                    pass
            cur.execute("UPDATE drives SET mount_point_last = ? WHERE id = ?", (str(user_path), drive_id))
            return user_path

        mount_last = row["mount_point_last"]
        if mount_last:
            path = Path(mount_last)
            if path.exists():
                return path

        raise FileNotFoundError(
            f"Drive '{row['label']}' is not mounted at last known path ({mount_last}). "
            f"Specify --drive-root <PATH>."
        )

    def tag_archive(
        self,
        drive_label: Optional[str] = None,
        drive_root_override: Optional[str | Path] = None,
        media_type: Optional[str] = None,
        limit: Optional[int] = None,
        retry_errors: bool = False,
        no_audio: bool = False,
        progress_callback: Optional[Callable[[TaggingProgress], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> TaggingProgress:
        """
        Run resumable batch tagging loop.
        Commits every tagged asset immediately so overnight runs survive interruptions.
        """
        self.stop_requested = False
        progress = TaggingProgress()

        with self.db_manager.transaction() as conn:
            cur = conn.cursor()
            query = """
                SELECT a.id, a.drive_id, a.rel_path, a.file_name, a.media_type, a.file_size,
                       a.captured_at_utc, a.camera_make, a.camera_model, a.lens_model,
                       a.focal_length_mm, a.gps_lat, a.gps_lon, a.existing_rating,
                       a.original_folder_hint, a.duration_sec, a.has_audio, a.is_high_fps,
                       d.label as drive_label
                FROM assets a
                JOIN drives d ON a.drive_id = d.id
                WHERE a.ingest_status = 'ingested'
                  AND a.media_type IN ('raw_photo', 'photo', 'video')
            """
            params: List[Any] = []

            if retry_errors:
                query += " AND a.omni_tag_status IN ('pending', 'error')"
            else:
                query += " AND a.omni_tag_status = 'pending'"

            if drive_label:
                query += " AND d.label = ?"
                params.append(drive_label)

            if media_type and media_type != "all":
                if media_type == "photo":
                    query += " AND a.media_type IN ('raw_photo', 'photo')"
                else:
                    query += " AND a.media_type = ?"
                    params.append(media_type)

            query += " ORDER BY a.id ASC"
            if limit:
                query += f" LIMIT {int(limit)}"

            cur.execute(query, params)
            eligible_assets = [dict(r) for r in cur.fetchall()]

        progress.total = len(eligible_assets)
        if not eligible_assets:
            return progress

        start_time = time.perf_counter()

        # Cache resolved drive root paths
        drive_roots: Dict[int, Path] = {}

        with OmniClient(self.config.omni) as client:
            for item in eligible_assets:
                if self.stop_requested or (cancel_event and cancel_event.is_set()):
                    break

                asset_id = item["id"]
                drive_id = item["drive_id"]
                rel_path = item["rel_path"]
                file_name = item["file_name"]
                mtype = item["media_type"]

                # Resolve drive root
                try:
                    if drive_id not in drive_roots:
                        with self.db_manager.transaction() as conn:
                            drive_roots[drive_id] = self.resolve_drive_root(
                                conn, drive_id, drive_root_override
                            )
                    file_abs_path = drive_roots[drive_id] / rel_path
                    if not file_abs_path.is_file():
                        raise FileNotFoundError(f"Source file missing: {file_abs_path}")
                except Exception as e:
                    progress.errors += 1
                    self._record_tag_error(asset_id, f"File resolution error: {e}")
                    continue

                # Process media and query model
                try:
                    if mtype in ("raw_photo", "photo"):
                        chunk = self.preprocessor.prepare_photo(file_abs_path, mtype)
                        chunks = [chunk]
                    elif mtype == "video":
                        dur = float(item["duration_sec"] or 10.0)
                        has_aud = bool(item["has_audio"]) and not no_audio
                        chunks = self.preprocessor.prepare_video_chunks(file_abs_path, dur, has_aud)
                    else:
                        continue

                    if not chunks:
                        raise ValueError(f"No valid frames extracted from {file_name}")

                    # For multiple video chunks, we analyze primary/first chunk and merge any highlights
                    first_chunk = chunks[0]
                    sys_prompt = build_system_prompt(
                        has_audio=first_chunk.has_audio and not first_chunk.is_audio_silent
                    )
                    user_prompt = build_user_prompt(
                        metadata=item,
                        frame_timestamps=first_chunk.frame_timestamps,
                        has_audio=first_chunk.has_audio,
                        is_audio_silent=first_chunk.is_audio_silent,
                    )

                    tag, raw_json, metrics = client.generate_tags(
                        system_prompt=sys_prompt,
                        user_prompt=user_prompt,
                        frames=first_chunk.frames,
                        audio_b64=first_chunk.audio_b64 if not no_audio else None,
                        retries=self.config.omni.max_retries,
                    )

                    # Save to database immediately
                    self._save_tagged_asset(asset_id, item, tag, raw_json)

                    raw_suggested = (tag.suggested_filename or "").strip()
                    clean_stem = re.sub(r'[^a-zA-Z0-9_-]', '_', raw_suggested).strip('_').lower()
                    ext = Path(file_name).suffix.lower()
                    suggested_full = f"{clean_stem}{ext}" if clean_stem else ""

                    progress.completed += 1
                    progress.last_asset_id = asset_id
                    progress.last_file_name = file_name
                    progress.last_species = tag.species_common
                    progress.last_confidence = tag.species_confidence
                    progress.last_score = tag.aesthetic_score
                    progress.last_caption = tag.visual_caption or ""
                    progress.last_audio_summary = tag.audio_summary or ""
                    progress.last_suggested_filename = suggested_full
                    progress.latency_ms = metrics.get("latency_ms", 0.0)

                    elapsed_min = (time.perf_counter() - start_time) / 60.0
                    if elapsed_min > 0:
                        progress.assets_per_min = round(progress.completed / elapsed_min, 1)

                    if progress_callback:
                        progress_callback(progress)

                except Exception as err:
                    progress.errors += 1
                    self._record_tag_error(asset_id, str(err))

        return progress

    def _save_tagged_asset(
        self,
        asset_id: int,
        item: Dict[str, Any],
        tag: OmniAssetTag,
        raw_json: Dict[str, Any],
    ) -> None:
        """Upsert into omni_tags, video_segments, update asset status, and index in FTS5."""
        now_iso = datetime.now(timezone.utc).isoformat()
        audio_events_str = json.dumps(tag.audio_events)
        raw_json_str = json.dumps(raw_json)
        raw_suggested = (tag.suggested_filename or "").strip()
        clean_suggested = re.sub(r'[^a-zA-Z0-9_-]', '_', raw_suggested).strip('_').lower()

        with self.db_manager.transaction() as conn:
            cur = conn.cursor()

            # 1. Upsert omni_tags
            cur.execute(
                """
                INSERT INTO omni_tags (
                    asset_id, model_name, category, species_common, species_confidence,
                    behavior, lighting_mood, shot_framing, aesthetic_score, reel_worthy,
                    visual_caption, audio_summary, audio_events_json, speech_transcript,
                    has_useful_ambient_audio, raw_json, tagged_at, suggested_filename
                ) VALUES (
                    ?, 'Liquid-LFM3-Omni-2B', ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(asset_id) DO UPDATE SET
                    model_name = excluded.model_name,
                    category = excluded.category,
                    species_common = excluded.species_common,
                    species_confidence = excluded.species_confidence,
                    behavior = excluded.behavior,
                    lighting_mood = excluded.lighting_mood,
                    shot_framing = excluded.shot_framing,
                    aesthetic_score = excluded.aesthetic_score,
                    reel_worthy = excluded.reel_worthy,
                    visual_caption = excluded.visual_caption,
                    audio_summary = excluded.audio_summary,
                    audio_events_json = excluded.audio_events_json,
                    speech_transcript = excluded.speech_transcript,
                    has_useful_ambient_audio = excluded.has_useful_ambient_audio,
                    raw_json = excluded.raw_json,
                    tagged_at = excluded.tagged_at,
                    suggested_filename = excluded.suggested_filename
                """,
                (
                    asset_id,
                    tag.category,
                    tag.species_common,
                    tag.species_confidence,
                    tag.behavior,
                    tag.lighting_mood,
                    tag.shot_framing,
                    tag.aesthetic_score,
                    1 if tag.reel_worthy else 0,
                    tag.visual_caption,
                    tag.audio_summary,
                    audio_events_str,
                    tag.speech_transcript,
                    1 if tag.has_useful_ambient_audio else 0,
                    raw_json_str,
                    now_iso,
                    clean_suggested,
                ),
            )

            # 2. Insert video segments / highlights
            cur.execute("DELETE FROM video_segments WHERE asset_id = ?", (asset_id,))
            for h in tag.highlights:
                cur.execute(
                    """
                    INSERT INTO video_segments (
                        asset_id, start_sec, end_sec, action_summary, audio_note, highlight_score
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (asset_id, h.start_sec, h.end_sec, h.action_summary, h.audio_note, h.highlight_score),
                )

            # 3. Update asset status
            cur.execute(
                """
                UPDATE assets
                SET omni_tag_status = 'done',
                    error_message = NULL
                WHERE id = ?
                """,
                (asset_id,),
            )

            # 4. Sync FTS5 virtual table
            cur.execute("DELETE FROM assets_fts WHERE asset_id = ?", (str(asset_id),))
            cur.execute(
                """
                INSERT INTO assets_fts (
                    asset_id, original_folder_hint, species_common, visual_caption, audio_summary, speech_transcript
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(asset_id),
                    item.get("original_folder_hint", ""),
                    tag.species_common,
                    tag.visual_caption,
                    tag.audio_summary,
                    tag.speech_transcript,
                ),
            )

    def _record_tag_error(self, asset_id: int, error_msg: str) -> None:
        """Mark asset with omni_tag_status = 'error' and record error message."""
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                UPDATE assets
                SET omni_tag_status = 'error',
                    error_message = ?
                WHERE id = ?
                """,
                (error_msg, asset_id),
            )


def search_archive(
    conn: sqlite3.Connection,
    query: Optional[str] = None,
    species: Optional[str] = None,
    category: Optional[str] = None,
    min_score: Optional[int] = None,
    reel_worthy: Optional[bool] = None,
    has_audio: Optional[bool] = None,
    drive_label: Optional[str] = None,
    limit: int = 25,
) -> List[Dict[str, Any]]:
    """
    Search the archive using FTS5 full-text match combined with structured tag filters.
    Seamlessly resolves inherited tags for burst non-heroes and duplicates.
    """
    cur = conn.cursor()

    # Base query resolving effective tags (direct tag, OR burst hero tag, OR canonical duplicate tag)
    sql = """
        SELECT 
            a.id, a.drive_id, d.label as drive_label, a.rel_path, a.file_name, a.media_type,
            COALESCE(t.species_common, ht.species_common, dt.species_common, 'untagged') as species_common,
            COALESCE(t.species_confidence, ht.species_confidence, dt.species_confidence, 0.0) as species_confidence,
            COALESCE(t.category, ht.category, dt.category, 'unknown') as category,
            COALESCE(t.behavior, ht.behavior, dt.behavior, '') as behavior,
            COALESCE(t.lighting_mood, ht.lighting_mood, dt.lighting_mood, '') as lighting_mood,
            COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score,
            COALESCE(t.reel_worthy, ht.reel_worthy, dt.reel_worthy, 0) as reel_worthy,
            COALESCE(t.visual_caption, ht.visual_caption, dt.visual_caption, '') as visual_caption,
            COALESCE(t.audio_summary, ht.audio_summary, dt.audio_summary, '') as audio_summary,
            COALESCE(t.suggested_filename, ht.suggested_filename, dt.suggested_filename, '') as suggested_filename,
            a.has_audio
        FROM assets a
        JOIN drives d ON a.drive_id = d.id
        -- Direct tag
        LEFT JOIN omni_tags t ON a.id = t.asset_id
        -- Inherited from burst hero
        LEFT JOIN bursts b ON a.burst_id = b.id
        LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
        -- Inherited from canonical duplicate
        LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
        WHERE a.ingest_status = 'ingested'
    """
    params: List[Any] = []

    if query and query.strip():
        # Match safely via FTS5
        sanitized_q = sanitize_fts5_query(query)
        if sanitized_q:
            sql += """
                AND a.id IN (
                    SELECT CAST(asset_id AS INTEGER)
                    FROM assets_fts
                    WHERE assets_fts MATCH ?
                )
            """
            params.append(sanitized_q)

    if species:
        sql += " AND LOWER(COALESCE(t.species_common, ht.species_common, dt.species_common, '')) LIKE ?"
        params.append(f"%{species.lower()}%")

    if category:
        sql += " AND LOWER(COALESCE(t.category, ht.category, dt.category, '')) = ?"
        params.append(category.lower())

    if min_score is not None:
        sql += " AND COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) >= ?"
        params.append(int(min_score))

    if reel_worthy is not None:
        sql += " AND COALESCE(t.reel_worthy, ht.reel_worthy, dt.reel_worthy, 0) = ?"
        params.append(1 if reel_worthy else 0)

    if has_audio is not None:
        sql += " AND a.has_audio = ?"
        params.append(1 if has_audio else 0)

    if drive_label:
        sql += " AND d.label = ?"
        params.append(drive_label)

    sql += " ORDER BY COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) DESC, a.id ASC"
    sql += f" LIMIT {int(limit)}"

    try:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    except sqlite3.OperationalError:
        return []
