"""Reorganization planner preserving stem grouping, atomic moves, and collision resolution."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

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
                a.is_duplicate_of_asset_id, a.omni_tag_status, a.custom_filename_stem,
                g.file_stem, g.parent_rel_dir,
                COALESCE(t.species_common, ht.species_common, dt.species_common, 'Unidentified') as species_common,
                COALESCE(t.category, ht.category, dt.category, 'Uncategorized') as category,
                COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score,
                COALESCE(
                    NULLIF(TRIM(a.custom_filename_stem), ''),
                    NULLIF(TRIM(t.suggested_filename), ''),
                    NULLIF(TRIM(ht.suggested_filename), ''),
                    NULLIF(TRIM(dt.suggested_filename), ''),
                    ''
                ) as suggested_filename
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
        custom_member = next((m for m in member_rows if (m["custom_filename_stem"] or "").strip()), None)
        sug_member = next((m for m in member_rows if (m["suggested_filename"] or "").strip()), None)
        raw_suggested = (
            custom_member["custom_filename_stem"].strip()
            if custom_member
            else (sug_member["suggested_filename"].strip() if sug_member else "")
        )
        base_stem = rep_row["file_stem"] or Path(rep_row["file_name"]).stem
        base_suggested = sanitize_path_segment(raw_suggested, fallback="") or base_stem
        uses_ai_stem = bool(pattern and ("{suggested_filename}" in pattern or "{new_stem}" in pattern))

        group_meta = {
            "category": rep_row["category"],
            "species_common": rep_row["species_common"],
            "captured_at_utc": rep_row["captured_at_utc"],
            "mtime_utc": rep_row["mtime_utc"],
            "aesthetic_score": rep_row["aesthetic_score"],
            "suggested_filename": base_suggested,
        }

        # Check if the destination path for the group needs collision disambiguation
        candidate_stem = base_stem
        candidate_suggested = base_suggested
        collision_found = False

        # Find a clean candidate stem that doesn't conflict for ANY member of the group
        disambiguation_idx = 0
        while True:
            has_conflict = False
            group_meta["suggested_filename"] = candidate_suggested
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
            candidate_suggested = f"{base_suggested}_{disambiguation_idx:02d}"
            collision_found = True

        if collision_found:
            collisions_count += 1

        effective_op_stem = candidate_suggested if uses_ai_stem else candidate_stem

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
                    stem=effective_op_stem,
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


def create_in_place_rename_plan(
    db_mgr: DatabaseManager,
    drive_id: int,
    asset_ids: Optional[List[int]] = None,
) -> PlanSummary:
    """
    Generate an atomic in-place rename plan keeping every file in its current directory.
    Uses custom_filename_stem -> AI suggested_filename -> inherited hero/duplicate stem.
    """
    run_id = f"rename_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    now_utc = datetime.now(timezone.utc).isoformat()

    if asset_ids is not None and len(asset_ids) == 0:
        return PlanSummary(
            run_id=run_id,
            created_at_utc=now_utc,
            target_root=Path("."),
            mode="move",
            total_assets=0,
            total_groups=0,
        )

    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT label, mount_point_last FROM drives WHERE id = ?", (drive_id,))
        drive_row = cur.fetchone()
        if not drive_row:
            raise ValueError(f"Drive ID {drive_id} not found in database.")
        mount_last = drive_row["mount_point_last"]
        if not mount_last:
            raise ValueError(f"Drive {drive_row['label']} has no recorded mount point.")
        mount_path = Path(mount_last).resolve()

        query = """
            SELECT
                a.id, a.drive_id, a.group_id, a.rel_path, a.file_name, a.ext, a.media_type,
                a.is_burst_hero, a.custom_filename_stem,
                COALESCE(
                    NULLIF(TRIM(a.custom_filename_stem), ''),
                    NULLIF(TRIM(t.suggested_filename), ''),
                    NULLIF(TRIM(ht.suggested_filename), ''),
                    NULLIF(TRIM(dt.suggested_filename), ''),
                    ''
                ) as effective_stem
            FROM assets a
            LEFT JOIN omni_tags t ON a.id = t.asset_id
            LEFT JOIN bursts b ON a.burst_id = b.id
            LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
            LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
            WHERE a.drive_id = ? AND a.ingest_status = 'ingested'
        """
        params: List[Any] = [drive_id]

        if asset_ids is not None:
            placeholders = ",".join("?" for _ in asset_ids)
            query += f"""
                AND (
                    a.id IN ({placeholders})
                    OR (
                        a.group_id IS NOT NULL AND a.group_id IN (
                            SELECT DISTINCT group_id FROM assets
                            WHERE id IN ({placeholders}) AND group_id IS NOT NULL
                        )
                    )
                )
            """
            params.extend(asset_ids)
            params.extend(asset_ids)

        query += " ORDER BY a.group_id, a.id ASC"
        cur.execute(query, params)
        rows = cur.fetchall()

    if not rows:
        return PlanSummary(
            run_id=run_id,
            created_at_utc=now_utc,
            target_root=mount_path,
            mode="move",
            total_assets=0,
            total_groups=0,
        )

    groups_dict: Dict[str, List[sqlite3.Row]] = {}
    all_source_paths_lower: Set[str] = set()
    for r in rows:
        key = f"group_{r['group_id']}" if r["group_id"] else f"asset_{r['id']}"
        groups_dict.setdefault(key, []).append(r)
        clean_rel = str(r["rel_path"]).replace("\\", "/").lstrip("/")
        all_source_paths_lower.add(str((mount_path / clean_rel).resolve()).lower())

    operations: List[PlannedOperation] = []
    skipped: List[Dict[str, Any]] = []
    collisions_count = 0
    claimed_destinations_lower: Set[str] = set()
    planned_groups = 0

    for _g_key, member_rows in groups_dict.items():
        # Pick representative stem (preferring custom_filename_stem, then burst hero, then first non-empty)
        raw_stem = ""
        for m in member_rows:
            if (m["custom_filename_stem"] or "").strip():
                raw_stem = m["custom_filename_stem"].strip()
                break
        if not raw_stem:
            hero = next((m for m in member_rows if m["is_burst_hero"] == 1 and (m["effective_stem"] or "").strip()), None)
            if hero:
                raw_stem = hero["effective_stem"].strip()
            else:
                first_non_empty = next((m for m in member_rows if (m["effective_stem"] or "").strip()), None)
                if first_non_empty:
                    raw_stem = first_non_empty["effective_stem"].strip()

        base_stem = sanitize_path_segment(raw_stem, fallback="")[:120].rstrip("._ ")
        if not base_stem:
            for m in member_rows:
                skipped.append({"asset_id": m["id"], "rel_path": m["rel_path"], "reason": "No target filename"})
            continue

        # Check if all members already have this exact stem
        if all(Path(m["file_name"]).stem == base_stem for m in member_rows):
            for m in member_rows:
                skipped.append({"asset_id": m["id"], "rel_path": m["rel_path"], "reason": "Already matches target stem"})
            continue

        # Resolve source paths first
        member_sources: List[Tuple[sqlite3.Row, Path, str]] = []
        missing_source = False
        for m in member_rows:
            clean_rel = str(m["rel_path"]).replace("\\", "/").lstrip("/")
            src_abs = (mount_path / clean_rel).resolve()
            if not src_abs.exists():
                skipped.append({"asset_id": m["id"], "rel_path": m["rel_path"], "reason": f"Source missing: {src_abs}"})
                missing_source = True
                continue
            ext = m["ext"] or Path(m["file_name"]).suffix
            member_sources.append((m, src_abs, ext))

        if not member_sources:
            continue
        if missing_source and len(member_sources) == 0:
            continue

        candidate_stem = base_stem
        collision_found = False
        disambiguation_idx = 0

        while True:
            has_conflict = False
            for _m, src_abs, ext in member_sources:
                dest = src_abs.parent / f"{candidate_stem}{ext}"
                dest_lower = str(dest).lower()
                if dest_lower in claimed_destinations_lower:
                    has_conflict = True
                    break
                if dest.exists() and dest_lower not in all_source_paths_lower:
                    has_conflict = True
                    break
            if not has_conflict:
                break
            disambiguation_idx += 1
            candidate_stem = f"{base_stem}_{disambiguation_idx:02d}"
            collision_found = True

        if collision_found:
            collisions_count += 1

        planned_groups += 1
        for m, src_abs, ext in member_sources:
            dest = src_abs.parent / f"{candidate_stem}{ext}"
            claimed_destinations_lower.add(str(dest).lower())
            operations.append(
                PlannedOperation(
                    asset_id=m["id"],
                    group_id=m["group_id"],
                    media_type=m["media_type"],
                    stem=candidate_stem,
                    ext=ext,
                    old_abs_path=src_abs,
                    new_abs_path=dest,
                    mode="move",
                    collision_resolved=collision_found,
                )
            )

    return PlanSummary(
        run_id=run_id,
        created_at_utc=now_utc,
        target_root=mount_path,
        mode="move",
        total_assets=len(operations),
        total_groups=planned_groups,
        operations=operations,
        collisions_resolved=collisions_count,
        skipped_assets=skipped,
    )


def create_quarantine_plan(
    db_mgr: DatabaseManager,
    drive_id: int,
    target_type: Literal["duplicates", "burst_non_heroes"],
    asset_ids: Optional[List[int]] = None,
) -> PlanSummary:
    """
    Plan a reversible move of exact duplicates or burst non-heroes (and their group siblings)
    into <drive_mount>/_Foldy_Quarantine/<target_type>/<rel_path>.
    """
    run_id = f"quarantine_{target_type}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    now_utc = datetime.now(timezone.utc).isoformat()

    with db_mgr.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT label, mount_point_last FROM drives WHERE id = ?", (drive_id,))
        drive_row = cur.fetchone()
        if not drive_row:
            raise ValueError(f"Drive ID {drive_id} not found in database.")
        mount_last = drive_row["mount_point_last"]
        if not mount_last:
            raise ValueError(f"Drive {drive_row['label']} has no recorded mount point.")
        mount_path = Path(mount_last).resolve()
        quarantine_root = mount_path / "_Foldy_Quarantine" / target_type

        if target_type == "duplicates":
            cond = "a.is_duplicate_of_asset_id IS NOT NULL"
        else:
            cond = "a.burst_id IS NOT NULL AND a.is_burst_hero = 0"

        sql = f"""
            SELECT a.id, a.group_id, a.rel_path, a.file_name, a.ext, a.media_type
            FROM assets a
            WHERE a.drive_id = ?
              AND a.ingest_status = 'ingested'
              AND a.rel_path NOT LIKE '_Foldy_Quarantine/%'
              AND (
                  {cond}
                  OR (
                      a.group_id IS NOT NULL AND a.group_id IN (
                          SELECT DISTINCT a2.group_id FROM assets a2
                          WHERE a2.drive_id = ? AND a2.group_id IS NOT NULL
                            AND ({cond.replace('a.', 'a2.')})
                      )
                  )
              )
        """
        params: List[Any] = [drive_id, drive_id]
        if asset_ids is not None:
            if not asset_ids:
                return PlanSummary(
                    run_id=run_id,
                    created_at_utc=now_utc,
                    target_root=quarantine_root,
                    mode="move",
                    total_assets=0,
                    total_groups=0,
                )
            placeholders = ",".join("?" for _ in asset_ids)
            sql += f" AND a.id IN ({placeholders})"
            params.extend(asset_ids)

        sql += " ORDER BY a.group_id, a.id ASC"
        rows = cur.execute(sql, params).fetchall()

    operations: List[PlannedOperation] = []
    skipped: List[Dict[str, Any]] = []
    claimed_lower: Set[str] = set()
    collisions_count = 0
    seen_groups: Set[str] = set()

    for r in rows:
        clean_rel = str(r["rel_path"]).replace("\\", "/").lstrip("/")
        src_abs = (mount_path / clean_rel).resolve()
        if not src_abs.exists():
            skipped.append({"asset_id": r["id"], "rel_path": r["rel_path"], "reason": "Source missing"})
            continue

        ext = r["ext"] or Path(r["file_name"]).suffix
        stem = Path(r["file_name"]).stem
        rel_parent = Path(clean_rel).parent
        dest_dir = quarantine_root / rel_parent

        candidate = stem
        idx = 0
        collided = False
        while True:
            dest = dest_dir / f"{candidate}{ext}"
            dl = str(dest).lower()
            if dl not in claimed_lower and not dest.exists():
                break
            idx += 1
            candidate = f"{stem}_{idx:02d}"
            collided = True

        if collided:
            collisions_count += 1
        claimed_lower.add(str(dest).lower())

        gkey = f"group_{r['group_id']}" if r["group_id"] else f"asset_{r['id']}"
        seen_groups.add(gkey)

        operations.append(
            PlannedOperation(
                asset_id=r["id"],
                group_id=r["group_id"],
                media_type=r["media_type"],
                stem=candidate,
                ext=ext,
                old_abs_path=src_abs,
                new_abs_path=dest,
                mode="move",
                collision_resolved=collided,
            )
        )

    return PlanSummary(
        run_id=run_id,
        created_at_utc=now_utc,
        target_root=quarantine_root,
        mode="move",
        total_assets=len(operations),
        total_groups=len(seen_groups),
        operations=operations,
        collisions_resolved=collisions_count,
        skipped_assets=skipped,
    )
