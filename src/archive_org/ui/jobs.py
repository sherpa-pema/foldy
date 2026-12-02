"""Background single-job runner for Scan & Tag with cooperative cancellation and SSE streaming."""

from __future__ import annotations

import json
from pathlib import Path
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from archive_org.config import AppConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.pipeline import IngestAgent, IngestStats
from archive_org.vision.pipeline import OmniVisionAgent, TaggingProgress


class JobManager:
    """Manages cooperative execution of scan and tagging background jobs."""

    def __init__(self, db_manager: DatabaseManager, config: AppConfig) -> None:
        self.db_manager = db_manager
        self.config = config
        self.active_job: Optional[Dict[str, Any]] = None
        self._cancel_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._subscribers: List[queue.Queue] = []

    def get_current(self) -> Optional[Dict[str, Any]]:
        """Return snapshot of current or most recently finished job."""
        with self._lock:
            if self.active_job is None:
                return None
            return dict(self.active_job)

    def subscribe(self) -> queue.Queue:
        """Register a new SSE client subscriber queue."""
        q: queue.Queue = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append(q)
            # Push immediate current state if exists
            if self.active_job:
                try:
                    q.put_nowait(dict(self.active_job))
                except queue.Full:
                    pass
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        """Remove an SSE client subscriber queue."""
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, state: Dict[str, Any]) -> None:
        """Send state snapshot to all SSE listeners."""
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(state)
            except queue.Full:
                pass

    def stop_current_job(self) -> Tuple[bool, str]:
        """Signal cooperative cancellation to the active job."""
        with self._lock:
            if not self.active_job or self.active_job.get("status") != "running":
                return False, "No active job is currently running."
            self._cancel_event.set()
            self.active_job["status"] = "stopping"
            snapshot = dict(self.active_job)

        self._broadcast(snapshot)
        return True, "Cancellation signal sent. Finishing current asset safely."

    def start_scan_job(
        self,
        folder_path: str,
        drive_label: str,
        limit: Optional[int] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """Launch read-only scan job immediately in a background worker thread."""
        with self._lock:
            if self.active_job and self.active_job.get("status") in ("running", "stopping"):
                return False, "A job is already running. Please wait or stop it first.", None

            job_id = f"scan_{int(time.time())}"
            self._cancel_event.clear()
            self.active_job = {
                "job_id": job_id,
                "type": "scan",
                "status": "running",
                "phase": "counting",
                "processed": 0,
                "total": 0,
                "rate_per_min": 0.0,
                "eta_sec": None,
                "current_file": "Counting media files...",
                "current_asset_id": None,
                "last_tag_preview": None,
                "errors_count": 0,
                "summary": None,
                "start_time": time.time(),
            }
            snapshot = dict(self.active_job)

        self._broadcast(snapshot)

        self._thread = threading.Thread(
            target=self._run_scan_worker,
            args=(folder_path, drive_label, limit),
            daemon=True,
        )
        self._thread.start()
        return True, "Scan started.", job_id

    def _run_scan_worker(
        self, folder_path: str, drive_label: str, limit: Optional[int]
    ) -> None:
        from archive_org.ingest.walker import count_media_files

        start_t = time.perf_counter()

        # Pre-count candidate files in the background thread so HTTP response is instant
        candidate_count = count_media_files(folder_path, self.config, limit=limit)
        with self._lock:
            if self.active_job:
                self.active_job["phase"] = "scanning"
                self.active_job["total"] = candidate_count
                self.active_job["current_file"] = ""
                snapshot = dict(self.active_job)
        self._broadcast(snapshot)

        def on_progress(file_name: str, scanned: int, newly_ingested: int) -> None:
            elapsed_min = (time.perf_counter() - start_t) / 60.0
            rate = round(scanned / elapsed_min, 1) if elapsed_min > 0 else 0.0
            with self._lock:
                if not self.active_job:
                    return
                self.active_job["phase"] = "scanning"
                self.active_job["processed"] = scanned
                self.active_job["current_file"] = file_name
                self.active_job["rate_per_min"] = rate
                target_total = self.active_job.get("total") or limit or 0
                if target_total and target_total > scanned and rate > 0:
                    self.active_job["eta_sec"] = int(((target_total - scanned) / rate) * 60)
                snapshot = dict(self.active_job)
            self._broadcast(snapshot)

        agent = IngestAgent(self.db_manager, self.config)
        try:
            stats: IngestStats = agent.ingest_drive(
                scan_path=folder_path,
                drive_label=drive_label,
                limit=limit,
                progress_callback=on_progress,
                cancel_event=self._cancel_event,
            )
            was_cancelled = self._cancel_event.is_set()
            with self._lock:
                if self.active_job:
                    self.active_job["status"] = "cancelled" if was_cancelled else "completed"
                    self.active_job["processed"] = stats.total_scanned
                    self.active_job["total"] = stats.total_scanned
                    self.active_job["errors_count"] = stats.errors
                    self.active_job["summary"] = {
                        "total_scanned": stats.total_scanned,
                        "newly_ingested": stats.newly_ingested,
                        "already_skipped": stats.already_ingested_skipped,
                        "errors": stats.errors,
                        "bursts_detected": stats.bursts_detected,
                        "heroes_elected": stats.heroes_elected,
                        "duplicates_detected": stats.duplicates_detected,
                        "total_bytes": stats.total_bytes,
                    }
                    snapshot = dict(self.active_job)
            self._broadcast(snapshot)
        except Exception as e:
            with self._lock:
                if self.active_job:
                    self.active_job["status"] = "error"
                    self.active_job["summary"] = {"error": str(e)}
                    snapshot = dict(self.active_job)
            self._broadcast(snapshot)

    def start_tag_job(
        self,
        drive_label: Optional[str] = None,
        drive_root: Optional[str] = None,
        media_type: str = "all",
        limit: Optional[int] = None,
        include_audio: bool = True,
        retry_errors: bool = False,
        force_retag: bool = False,
    ) -> Tuple[bool, str, Optional[str]]:
        """Launch multimodal tagging job in a background worker thread."""
        with self._lock:
            if self.active_job and self.active_job.get("status") in ("running", "stopping"):
                return False, "A job is already running. Please wait or stop it first.", None

            job_id = f"tag_{int(time.time())}"
            self._cancel_event.clear()
            self.active_job = {
                "job_id": job_id,
                "type": "tag",
                "status": "running",
                "processed": 0,
                "total": 0,
                "rate_per_min": 0.0,
                "eta_sec": None,
                "current_file": "",
                "current_asset_id": None,
                "last_tag_preview": None,
                "errors_count": 0,
                "summary": None,
                "start_time": time.time(),
            }
            snapshot = dict(self.active_job)

        self._broadcast(snapshot)

        self._thread = threading.Thread(
            target=self._run_tag_worker,
            args=(drive_label, drive_root, media_type, limit, include_audio, retry_errors, force_retag),
            daemon=True,
        )
        self._thread.start()
        return True, "Tagging job started.", job_id

    def _run_tag_worker(
        self,
        drive_label: Optional[str],
        drive_root: Optional[str],
        media_type: str,
        limit: Optional[int],
        include_audio: bool,
        retry_errors: bool,
        force_retag: bool,
    ) -> None:
        def on_tag_progress(p: TaggingProgress) -> None:
            with self._lock:
                if not self.active_job:
                    return
                self.active_job["processed"] = p.completed
                self.active_job["total"] = p.total
                self.active_job["rate_per_min"] = p.assets_per_min
                self.active_job["errors_count"] = p.errors
                self.active_job["current_file"] = p.last_file_name
                self.active_job["current_asset_id"] = p.last_asset_id

                if p.total > p.completed and p.assets_per_min > 0:
                    remaining = p.total - p.completed
                    self.active_job["eta_sec"] = int((remaining / p.assets_per_min) * 60)

                if p.last_species:
                    self.active_job["last_tag_preview"] = {
                        "asset_id": p.last_asset_id,
                        "file_name": p.last_file_name,
                        "species": p.last_species,
                        "confidence": p.last_confidence,
                        "score": p.last_score,
                        "caption": p.last_caption,
                        "audio_summary": p.last_audio_summary,
                        "suggested_filename": p.last_suggested_filename,
                        "new_file_name": p.last_suggested_filename,
                        "description": p.last_caption,
                        "latency_ms": p.latency_ms,
                    }
                snapshot = dict(self.active_job)
            self._broadcast(snapshot)

        agent = OmniVisionAgent(self.db_manager, self.config)
        try:
            m_type = None if media_type == "all" else media_type
            p_res = agent.tag_archive(
                drive_label=drive_label,
                drive_root_override=drive_root,
                media_type=m_type,
                limit=limit,
                retry_errors=retry_errors,
                force_retag=force_retag,
                no_audio=not include_audio,
                progress_callback=on_tag_progress,
                cancel_event=self._cancel_event,
            )
            was_cancelled = self._cancel_event.is_set()
            with self._lock:
                if self.active_job:
                    self.active_job["status"] = "cancelled" if was_cancelled else "completed"
                    self.active_job["processed"] = p_res.completed
                    self.active_job["total"] = p_res.total
                    self.active_job["errors_count"] = p_res.errors
                    self.active_job["summary"] = {
                        "completed": p_res.completed,
                        "total": p_res.total,
                        "errors": p_res.errors,
                        "rate_per_min": p_res.assets_per_min,
                        "skip_summary": p_res.skip_summary,
                    }
                    snapshot = dict(self.active_job)
            self._broadcast(snapshot)
        except Exception as e:
            with self._lock:
                if self.active_job:
                    self.active_job["status"] = "error"
                    self.active_job["summary"] = {"error": str(e)}
                    snapshot = dict(self.active_job)
            self._broadcast(snapshot)
