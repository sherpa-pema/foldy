"""Safe two-way journaled relocation engine and reversible rollback manager."""

from __future__ import annotations

import os
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from archive_org.db.connection import DatabaseManager
from archive_org.organizer.planner import PlannedOperation, PlanSummary


@dataclass
class ExecutionReport:
    run_id: str
    mode: str
    total_planned: int
    success_count: int = 0
    failed_count: int = 0
    errors: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class RollbackReport:
    run_id: str
    total_to_rollback: int
    restored_count: int = 0
    failed_count: int = 0
    errors: List[Dict[str, Any]] = field(default_factory=list)


def _safe_move_path(src: Path, dest: Path) -> None:
    """Move file, handling Windows case-only renames via a temporary sibling path."""
    if str(src).lower() == str(dest).lower() and src.name != dest.name:
        tmp = src.parent / f".__tmp_rename_{uuid.uuid4().hex[:8]}{src.suffix}"
        shutil.move(str(src), str(tmp))
        shutil.move(str(tmp), str(dest))
    else:
        shutil.move(str(src), str(dest))


class RelocationEngine:
    """
    Executes non-destructive relocation operations with two-way journaling and complete rollback support.
    """

    def __init__(self, db_mgr: DatabaseManager) -> None:
        self.db_mgr = db_mgr

    def execute_plan(
        self,
        plan: PlanSummary,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> ExecutionReport:
        """
        Execute a planned reorganization with atomic two-way journaling.
        """
        report = ExecutionReport(
            run_id=plan.run_id,
            mode=plan.mode,
            total_planned=len(plan.operations),
        )

        now_utc = datetime.now(timezone.utc).isoformat()

        # Step 1: Pre-populate rename_journal entries with 'pending' status
        with self.db_mgr.transaction() as conn:
            cur = conn.cursor()
            for op in plan.operations:
                cur.execute(
                    """
                    INSERT INTO rename_journal (
                        run_id, asset_id, mode, old_abs_path, new_abs_path, status, executed_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        plan.run_id,
                        op.asset_id,
                        op.mode,
                        str(op.old_abs_path),
                        str(op.new_abs_path),
                        now_utc,
                    ),
                )

        # Step 2: Perform file operations sequentially
        total = len(plan.operations)
        for idx, op in enumerate(plan.operations, start=1):
            if progress_callback:
                progress_callback(idx, total, str(op.new_abs_path.name))

            src = op.old_abs_path
            dest = op.new_abs_path

            # Safety check: Source file must still exist
            if not src.exists():
                err_msg = f"Source file vanished before move: {src}"
                report.failed_count += 1
                report.errors.append({"asset_id": op.asset_id, "error": err_msg})
                self._update_journal_status(plan.run_id, op.asset_id, "failed")
                continue

            try:
                # Ensure destination directory exists
                dest.parent.mkdir(parents=True, exist_ok=True)

                # Move or Copy file
                if op.mode == "move":
                    _safe_move_path(src, dest)
                else:
                    shutil.copy2(str(src), str(dest))

                # Update database record and journal status
                self._record_successful_move(plan.run_id, op, dest)
                report.success_count += 1

            except Exception as e:
                report.failed_count += 1
                report.errors.append({"asset_id": op.asset_id, "error": str(e)})
                self._update_journal_status(plan.run_id, op.asset_id, "failed")

        return report

    def _record_successful_move(self, run_id: str, op: PlannedOperation, new_dest: Path) -> None:
        """Update assets record with new path and mark journal as success."""
        now_utc = datetime.now(timezone.utc).isoformat()
        with self.db_mgr.transaction() as conn:
            cur = conn.cursor()
            # Find drive mount to compute new rel_path
            cur.execute("SELECT d.mount_point_last FROM assets a JOIN drives d ON a.drive_id = d.id WHERE a.id = ?", (op.asset_id,))
            row = cur.fetchone()
            mount_last = row[0] if row and row[0] else ""

            new_rel = str(new_dest)
            if mount_last:
                try:
                    new_rel = str(new_dest.relative_to(Path(mount_last).resolve())).replace("\\", "/")
                except ValueError:
                    # Target root is on a different drive or outside original mount
                    new_rel = str(new_dest).replace("\\", "/")

            cur.execute(
                """
                UPDATE assets 
                SET rel_path = ?, file_name = ?
                WHERE id = ?
                """,
                (new_rel, new_dest.name, op.asset_id),
            )

            if op.group_id is not None:
                try:
                    cur.execute(
                        "UPDATE asset_groups SET file_stem = ? WHERE id = ?",
                        (new_dest.stem, op.group_id),
                    )
                except sqlite3.IntegrityError:
                    pass

            cur.execute(
                """
                UPDATE rename_journal
                SET status = 'success', executed_at = ?
                WHERE run_id = ? AND asset_id = ?
                """,
                (now_utc, run_id, op.asset_id),
            )

    def _update_journal_status(self, run_id: str, asset_id: int, status: str) -> None:
        """Update single journal entry status."""
        with self.db_mgr.transaction() as conn:
            conn.execute(
                "UPDATE rename_journal SET status = ? WHERE run_id = ? AND asset_id = ?",
                (status, run_id, asset_id),
            )

    def rollback_run(
        self,
        run_id: str,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> RollbackReport:
        """
        Revert all successful file operations for run_id in reverse order.
        Moves files back to old_abs_path and restores asset paths in database.
        """
        with self.db_mgr.session() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, asset_id, mode, old_abs_path, new_abs_path
                FROM rename_journal
                WHERE run_id = ? AND status = 'success'
                ORDER BY id DESC
                """,
                (run_id,),
            )
            entries = cur.fetchall()

        report = RollbackReport(run_id=run_id, total_to_rollback=len(entries))
        if not entries:
            return report

        total = len(entries)
        for idx, entry in enumerate(entries, start=1):
            j_id = entry["id"]
            asset_id = entry["asset_id"]
            mode = entry["mode"]
            old_path = Path(entry["old_abs_path"])
            new_path = Path(entry["new_abs_path"])

            if progress_callback:
                progress_callback(idx, total, old_path.name)

            try:
                if mode == "move":
                    if not new_path.exists():
                        raise FileNotFoundError(f"Cannot rollback: current file not found at {new_path}")
                    old_path.parent.mkdir(parents=True, exist_ok=True)
                    _safe_move_path(new_path, old_path)
                elif mode == "copy":
                    # For copy operations, delete the copied destination file
                    if new_path.exists():
                        os.remove(new_path)

                # Restore database asset path
                with self.db_mgr.transaction() as conn:
                    cur = conn.cursor()
                    cur.execute("SELECT d.mount_point_last FROM assets a JOIN drives d ON a.drive_id = d.id WHERE a.id = ?", (asset_id,))
                    row = cur.fetchone()
                    mount_last = row[0] if row and row[0] else ""

                    restored_rel = str(old_path)
                    if mount_last:
                        try:
                            restored_rel = str(old_path.relative_to(Path(mount_last).resolve())).replace("\\", "/")
                        except ValueError:
                            restored_rel = str(old_path).replace("\\", "/")

                    cur.execute(
                        "UPDATE assets SET rel_path = ?, file_name = ? WHERE id = ?",
                        (restored_rel, old_path.name, asset_id),
                    )

                    g_row = cur.execute("SELECT group_id FROM assets WHERE id = ?", (asset_id,)).fetchone()
                    if g_row and g_row["group_id"] is not None:
                        try:
                            cur.execute(
                                "UPDATE asset_groups SET file_stem = ? WHERE id = ?",
                                (old_path.stem, g_row["group_id"]),
                            )
                        except sqlite3.IntegrityError:
                            pass

                    cur.execute(
                        "UPDATE rename_journal SET status = 'rolled_back' WHERE id = ?",
                        (j_id,),
                    )

                report.restored_count += 1

            except Exception as e:
                report.failed_count += 1
                report.errors.append({"asset_id": asset_id, "error": str(e)})

        return report

    def list_runs(self) -> List[Dict[str, Any]]:
        """List historical relocation runs with aggregated metrics."""
        with self.db_mgr.session() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT 
                    run_id, mode,
                    MIN(executed_at) as started_at,
                    MAX(executed_at) as completed_at,
                    COUNT(*) as total_operations,
                    SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) as success_count,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) as failed_count,
                    SUM(CASE WHEN status = 'rolled_back' THEN 1 ELSE 0 END) as rolled_back_count
                FROM rename_journal
                GROUP BY run_id
                ORDER BY MIN(executed_at) DESC
                """
            )
            rows = cur.fetchall()
            return [dict(r) for r in rows]
