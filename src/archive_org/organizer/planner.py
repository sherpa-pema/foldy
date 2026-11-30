"""Reorganization planner preserving stem grouping, atomic moves, and collision resolution."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from archive_org.db.connection import DatabaseManager
from archive_org.organizer.rules import build_destination_path, sanitize_path_segment


@dataclass
class PlannedOperation:
    asset_id: int
    group_id: Optional[int]
    media_type: str
    stem: str
    ext: str
    old_abs_path: Path
    new_abs_path: Path
    mode: str  # 'move' or 'copy'
    collision_resolved: bool = False


@dataclass
class PlanSummary:
    run_id: str
    created_at_utc: str
    target_root: Path
    mode: str
    total_assets: int
    total_groups: int
    operations: List[PlannedOperation] = field(default_factory=list)
    collisions_resolved: int = 0
    skipped_assets: List[Dict[str, Any]] = field(default_factory=list)


def create_organization_plan(
    db_mgr: DatabaseManager,
    drive_id: int,
    target_root: str | Path,
    pattern: Optional[str] = None,
    mode: str = "move",
    only_tagged: bool = False,
    min_score: Optional[float] = None,
    category_filter: Optional[str] = None,
) -> PlanSummary:
    """
    Generate an atomic reorganization plan preserving RAW + JPG + XMP stem grouping.
    Guarantees all members of an asset group receive the exact same destination folder and stem.
    Does NOT touch files on disk (pure calculation / dry-run).
    """
    target_path = Path(target_root).resolve()
    target_path.mkdir(parents=True, exist_ok=True)

    run_id = f"plan_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    now_utc = datetime.now(timezone.utc).isoformat()

    operations: List[PlannedOperation] = []
    skipped: List[Dict[str, Any]] = []
    collisions_count = 0

    with db_mgr.session() as conn:
        cur = conn.cursor()

        # 1. Fetch drive mount point
        cur.execute("SELECT label, mount_point_last FROM drives WHERE id = ?", (drive_id,))
        drive_row = cur.fetchone()
        if not drive_row:
            raise ValueError(f"Drive ID {drive_id} not found in database.")

        mount_last = drive_row["mount_point_last"]
        if not mount_last:
            raise ValueError(f"Drive {drive_row['label']} has no recorded mount point.")

        mount_path = Path(mount_last).resolve()

        # 2. Query assets with effective tags (inherited from burst hero or canonical duplicate if untagged)
        query = """
            SELECT 
                a.id, a.drive_id, a.group_id, a.rel_path, a.file_name, a.ext, a.media_type,
                a.file_size, a.captured_at_utc, a.mtime_utc, a.is_burst_hero, a.burst_id,
                a.is_duplicate_of_asset_id, a.omni_tag_status,
                g.file_stem, g.parent_rel_dir,
                COALESCE(t.species_common, ht.species_common, dt.species_common, 'Unidentified') as species_common,
                COALESCE(t.category, ht.category, dt.category, 'Uncategorized') as category,
                COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score
            FROM assets a
            LEFT JOIN asset_groups g ON a.group_id = g.id
            LEFT JOIN omni_tags t ON a.id = t.asset_id
            LEFT JOIN bursts b ON a.burst_id = b.id
            LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
            LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
            WHERE a.drive_id = ? AND a.ingest_status = 'ingested'
        """
        params: List[Any] = [drive_id]

        if only_tagged:
            query += " AND (t.species_common IS NOT NULL OR ht.species_common IS NOT NULL OR dt.species_common IS NOT NULL)"

        if min_score is not None:
            query += " AND COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) >= ?"
            params.append(min_score)

        if category_filter:
            query += " AND LOWER(COALESCE(t.category, ht.category, dt.category, '')) = ?"
            params.append(category_filter.lower())

        query += " ORDER BY a.group_id, a.id ASC"

        cur.execute(query, params)
        rows = cur.fetchall()

    if not rows:
        return PlanSummary(
            run_id=run_id,
            created_at_utc=now_utc,
            target_root=target_path,
            mode=mode,
            total_assets=0,
            total_groups=0,
            operations=[],
            collisions_resolved=0,
            skipped_assets=[],
        )

    # 3. Group rows by group_id (or asset id if group_id is null)
    # This guarantees that RAW + JPG + sidecars belonging to the same stem move together atomically
    groups_dict: Dict[str, List[sqlite3.Row]] = {}
    for r in rows:
        key = f"group_{r['group_id']}" if r["group_id"] else f"asset_{r['id']}"
        groups_dict.setdefault(key, []).append(r)

    # Set of assigned destination paths to prevent collisions within the plan and on disk
    claimed_destinations: Set[Path] = set()

    for g_key, member_rows in groups_dict.items():
        # Representative metadata for the group: choose hero or first member
        rep_row = next((m for m in member_rows if m["is_burst_hero"] == 1), member_rows[0])
        group_meta = {
            "category": rep_row["category"],
            "species_common": rep_row["species_common"],
            "captured_at_utc": rep_row["captured_at_utc"],
            "mtime_utc": rep_row["mtime_utc"],
            "aesthetic_score": rep_row["aesthetic_score"],
        }

        base_stem = rep_row["file_stem"] or Path(rep_row["file_name"]).stem

        # Check if the destination path for the group needs collision disambiguation
        candidate_stem = base_stem
        collision_found = False

        # Find a clean candidate stem that doesn't conflict for ANY member of the group
        disambiguation_idx = 0
        while True:
            has_conflict = False
            for m in member_rows:
                ext = m["ext"] or Path(m["file_name"]).suffix
                dest = build_destination_path(target_path, group_meta, candidate_stem, ext, pattern)
                if dest in claimed_destinations or (dest.exists() and mode == "move"):
                    # Destination is already claimed by another planned file or exists on disk
                    has_conflict = True
                    break

            if not has_conflict:
                break

            # Disambiguate stem: e.g. stem_01, stem_02
            disambiguation_idx += 1
            candidate_stem = f"{base_stem}_{disambiguation_idx:02d}"
            collision_found = True

        if collision_found:
            collisions_count += 1

        # Now plan the operation for each member of the group
        for m in member_rows:
            ext = m["ext"] or Path(m["file_name"]).suffix
            dest = build_destination_path(target_path, group_meta, candidate_stem, ext, pattern)
            claimed_destinations.add(dest)

            # Resolve source absolute path safely
            clean_rel = str(m["rel_path"]).replace("\\", "/").lstrip("/")
            src_abs = (mount_path / clean_rel).resolve()

            if not src_abs.exists():
                skipped.append({
                    "asset_id": m["id"],
                    "rel_path": m["rel_path"],
                    "reason": f"Source file does not exist on disk: {src_abs}",
                })
                continue

            operations.append(
                PlannedOperation(
                    asset_id=m["id"],
                    group_id=m["group_id"],
                    media_type=m["media_type"],
                    stem=candidate_stem,
                    ext=ext,
                    old_abs_path=src_abs,
                    new_abs_path=dest,
                    mode=mode,
                    collision_resolved=collision_found,
                )
            )

    return PlanSummary(
        run_id=run_id,
        created_at_utc=now_utc,
        target_root=target_path,
        mode=mode,
        total_assets=len(operations),
        total_groups=len(groups_dict),
        operations=operations,
        collisions_resolved=collisions_count,
        skipped_assets=skipped,
    )
