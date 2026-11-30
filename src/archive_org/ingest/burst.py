"""Burst clustering and Laplacian sharpness hero selection."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import imagehash
from archive_org.config import AppConfig


@dataclass
class ShotCandidate:
    group_id: Optional[int]
    folder: str
    primary_asset_id: int
    asset_ids: List[int] = field(default_factory=list)
    captured_at: Optional[datetime] = None
    captured_at_str: Optional[str] = None
    phash_str: Optional[str] = None
    phash: Optional[imagehash.ImageHash] = None
    sharpness_score: float = -1.0


def compute_phash_distance(
    hash1: Optional[imagehash.ImageHash],
    hash2: Optional[imagehash.ImageHash],
) -> int:
    """Calculate Hamming distance between two perceptual hashes. Returns 999 if either is None."""
    if hash1 is None or hash2 is None:
        return 999
    try:
        return int(hash1 - hash2)
    except Exception:
        return 999


def parse_timestamp(ts_str: Optional[str]) -> Optional[datetime]:
    """Parse ISO timestamp string into normalized UTC-aware datetime."""
    if not ts_str:
        return None
    try:
        s = ts_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def cluster_and_score_bursts(
    conn: sqlite3.Connection,
    drive_id: int,
    config: AppConfig,
) -> int:
    """
    Cluster photos into bursts per folder based on time window (<= 2.0s) and pHash similarity (<= 10).
    Elects the sharpest frame(s) as hero (is_burst_hero = 1) and marks remaining frames as
    omni_tag_status = 'skipped_non_hero'.
    Returns total number of bursts created.
    """
    cur = conn.cursor()

    # Query all photo/raw_photo assets on this drive that have pHash and are ingested
    cur.execute(
        """
        SELECT 
            a.id, a.group_id, a.media_type, a.captured_at_utc, a.mtime_utc,
            a.phash, a.sharpness_score, g.parent_rel_dir
        FROM assets a
        LEFT JOIN asset_groups g ON a.group_id = g.id
        WHERE a.drive_id = ? 
          AND a.media_type IN ('raw_photo', 'photo')
          AND a.ingest_status = 'ingested'
          AND a.is_duplicate_of_asset_id IS NULL
        ORDER BY g.parent_rel_dir, COALESCE(a.captured_at_utc, a.mtime_utc) ASC
        """,
        (drive_id,),
    )
    rows = cur.fetchall()
    if not rows:
        return 0

    # Clear previous bursts for this drive to ensure idempotent re-clustering
    cur.execute("DELETE FROM bursts WHERE drive_id = ?", (drive_id,))

    # Group by folder, then by group_id / single shot
    # assets in the same asset_group (e.g. RAW + JPG pair) are treated as 1 single shot
    folder_shots: Dict[str, Dict[str, ShotCandidate]] = {}

    for row in rows:
        folder = row["parent_rel_dir"] or ""
        group_id = row["group_id"]
        asset_id = row["id"]
        mtype = row["media_type"]
        ts_str = row["captured_at_utc"] or row["mtime_utc"]
        phash_str = row["phash"]
        sharpness = row["sharpness_score"] if row["sharpness_score"] is not None else -1.0

        if folder not in folder_shots:
            folder_shots[folder] = {}

        # Key within folder: either group_{group_id} or asset_{asset_id}
        shot_key = f"g_{group_id}" if group_id is not None else f"a_{asset_id}"

        if shot_key not in folder_shots[folder]:
            parsed_phash = None
            if phash_str:
                try:
                    parsed_phash = imagehash.hex_to_hash(phash_str)
                except Exception:
                    pass

            folder_shots[folder][shot_key] = ShotCandidate(
                group_id=group_id,
                folder=folder,
                primary_asset_id=asset_id,
                asset_ids=[asset_id],
                captured_at=parse_timestamp(ts_str),
                captured_at_str=ts_str,
                phash_str=phash_str,
                phash=parsed_phash,
                sharpness_score=sharpness,
            )
        else:
            cand = folder_shots[folder][shot_key]
            cand.asset_ids.append(asset_id)
            # Prefer JPG as primary asset for display/hero if present
            if mtype == "photo":
                cand.primary_asset_id = asset_id
            if sharpness > cand.sharpness_score:
                cand.sharpness_score = sharpness
            if not cand.phash and phash_str:
                cand.phash_str = phash_str
                try:
                    cand.phash = imagehash.hex_to_hash(phash_str)
                except Exception:
                    pass

    total_bursts_created = 0

    # Process each folder independently
    for folder, shots_map in folder_shots.items():
        shots = list(shots_map.values())
        # Filter shots that have valid timestamps and sort chronologically
        valid_shots = [s for s in shots if s.captured_at is not None]
        valid_shots.sort(key=lambda s: s.captured_at)  # type: ignore

        if len(valid_shots) < 2:
            continue

        current_cluster: List[ShotCandidate] = [valid_shots[0]]

        for i in range(1, len(valid_shots)):
            prev = valid_shots[i - 1]
            curr = valid_shots[i]

            time_diff = (curr.captured_at - prev.captured_at).total_seconds()  # type: ignore
            phash_dist = compute_phash_distance(curr.phash, prev.phash)

            # Check if within burst window and visually similar
            if 0.0 <= time_diff <= config.burst.time_window_sec and phash_dist <= config.burst.phash_max_distance:
                current_cluster.append(curr)
            else:
                if len(current_cluster) >= 2:
                    _save_burst(conn, cur, drive_id, current_cluster, config)
                    total_bursts_created += 1
                current_cluster = [curr]

        if len(current_cluster) >= 2:
            _save_burst(conn, cur, drive_id, current_cluster, config)
            total_bursts_created += 1

    return total_bursts_created


def _save_burst(
    conn: sqlite3.Connection,
    cur: sqlite3.Cursor,
    drive_id: int,
    cluster: List[ShotCandidate],
    config: AppConfig,
) -> None:
    """Commit a single clustered burst and update asset hero/non-hero statuses."""
    burst_len = len(cluster)
    hero_count = (
        config.burst.long_burst_hero_count
        if burst_len >= config.burst.long_burst_threshold
        else config.burst.normal_burst_hero_count
    )

    # Sort cluster by sharpness score descending
    sorted_by_sharpness = sorted(cluster, key=lambda s: s.sharpness_score, reverse=True)
    hero_shots = sorted_by_sharpness[:hero_count]
    hero_primary_id = hero_shots[0].primary_asset_id

    # Total assets in this burst across all shots
    all_asset_ids: List[int] = []
    hero_asset_ids: List[int] = []
    non_hero_asset_ids: List[int] = []

    hero_shot_set = set(id(s) for s in hero_shots)

    for s in cluster:
        all_asset_ids.extend(s.asset_ids)
        if id(s) in hero_shot_set:
            hero_asset_ids.append(s.primary_asset_id)
            # Other assets in same shot (e.g. RAW companion)
            for aid in s.asset_ids:
                if aid != s.primary_asset_id:
                    hero_asset_ids.append(aid)
        else:
            non_hero_asset_ids.extend(s.asset_ids)

    start_utc = cluster[0].captured_at_str
    end_utc = cluster[-1].captured_at_str

    # Insert into bursts table
    cur.execute(
        """
        INSERT INTO bursts (
            drive_id, hero_asset_id, asset_count, start_utc, end_utc
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (drive_id, hero_primary_id, len(all_asset_ids), start_utc, end_utc),
    )
    burst_id = cur.lastrowid

    # Update hero assets
    for aid in hero_asset_ids:
        cur.execute(
            """
            UPDATE assets
            SET burst_id = ?,
                is_burst_hero = 1
            WHERE id = ?
            """,
            (burst_id, aid),
        )

    # Update non-hero assets
    for aid in non_hero_asset_ids:
        cur.execute(
            """
            UPDATE assets
            SET burst_id = ?,
                is_burst_hero = 0,
                omni_tag_status = 'skipped_non_hero'
            WHERE id = ?
            """,
            (burst_id, aid),
        )
