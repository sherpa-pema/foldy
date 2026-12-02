"""FastAPI application, REST endpoints, SSE streams, and static asset routes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import ctypes
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import string
import subprocess
import sys
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional

logger = logging.getLogger("archive_org.ui.app")

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from archive_org.config import AppConfig, load_config
from archive_org.db.connection import DatabaseManager
from archive_org.db.fts import sanitize_fts5_query
from archive_org.ingest.drive import get_volume_serial_number
from archive_org.ingest.exif import find_exiftool_executable
from archive_org.ui.engine import EngineManager
from archive_org.ui.jobs import JobManager
from archive_org.ui.media import MediaManager, PLACEHOLDER_SVG
from archive_org.vision.server import check_server_health, discover_model_files, find_llama_server_executable
from archive_org.organizer import create_organization_plan, RelocationEngine


class ScanJobRequest(BaseModel):
    folder_path: str
    drive_label: str
    limit: Optional[int] = None


class TagJobRequest(BaseModel):
    drive_label: Optional[str] = None
    drive_root: Optional[str] = None
    media_type: str = "all"
    limit: Optional[int] = None
    include_audio: bool = True
    retry_errors: bool = False
    force_retag: bool = False


class RetagAssetRequest(BaseModel):
    include_audio: bool = True


class UpdateFilenameRequest(BaseModel):
    new_stem: str


class BatchRenameRequest(BaseModel):
    drive_id: int
    asset_ids: Optional[List[int]] = None


class BulkNameRequest(BaseModel):
    drive_id: int
    asset_ids: List[int]
    mode: Literal["template", "find_replace", "affix", "reset"]
    template: Optional[str] = None
    find_text: Optional[str] = None
    replace_text: Optional[str] = None
    prefix: Optional[str] = None
    suffix: Optional[str] = None


class ExportXmpRequest(BaseModel):
    drive_id: int
    only_tagged: bool = True


class QuarantineRequest(BaseModel):
    drive_id: int
    target_type: Literal["duplicates", "burst_non_heroes"]
    asset_ids: Optional[List[int]] = None
    dry_run: bool = False


class OrganizePreviewRequest(BaseModel):
    drive_id: int
    target_root: str
    pattern: Optional[str] = None
    mode: str = "move"
    only_tagged: bool = False
    min_score: Optional[float] = None
    category_filter: Optional[str] = None


class OrganizeRollbackRequest(BaseModel):
    run_id: str


def create_app(config: Optional[AppConfig] = None) -> FastAPI:
    """Factory function for FastAPI application."""
    if config is None:
        config = load_config()

    db_manager = DatabaseManager(config.database.path)
    db_manager.init_db()
    engine_manager = EngineManager(config)
    job_manager = JobManager(db_manager, config)
    media_manager = MediaManager(db_manager, config)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        # Ensure database is initialized
        db_manager.init_db()
        yield
        # Gracefully shut down managed engine on exit
        engine_manager.stop()

    app = FastAPI(
        title="Chungba Wildlife Archive Organizer",
        description="Local Minimalistic Studio UI for Wildlife Photography & Video Ingest + Multimodal Tagging",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.db_manager = db_manager
    app.state.config = config
    app.state.engine_manager = engine_manager
    app.state.job_manager = job_manager

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    static_dir = Path(__file__).parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=FileResponse)
    async def serve_index() -> FileResponse:
        index_file = static_dir / "index.html"
        if not index_file.exists():
            raise HTTPException(status_code=404, detail="index.html not found")
        return FileResponse(index_file)

    # -------------------------------------------------------------------------
    # 1. System & OS Helpers
    # -------------------------------------------------------------------------

    cached_deps: Optional[List[Dict[str, Any]]] = None

    def _probe_dependencies() -> List[Dict[str, Any]]:
        """Probe local CLI tools and model files (run in worker thread)."""
        deps: List[Dict[str, Any]] = []

        # Python
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        py_pass = sys.version_info >= (3, 13)
        deps.append({
            "name": "Python",
            "status": "PASS" if py_pass else "WARN",
            "version": py_ver,
            "details": sys.executable,
        })

        # ExifTool
        exiftool_bin = find_exiftool_executable()
        if exiftool_bin:
            try:
                res = subprocess.run([exiftool_bin, "-ver"], capture_output=True, text=True, timeout=5)
                deps.append({
                    "name": "ExifTool",
                    "status": "PASS",
                    "version": res.stdout.strip(),
                    "details": exiftool_bin,
                })
            except Exception as e:
                deps.append({"name": "ExifTool", "status": "FAIL", "version": "Error", "details": str(e)})
        else:
            deps.append({
                "name": "ExifTool",
                "status": "FAIL",
                "version": "Not Found",
                "details": "Install OliverBetz.ExifTool via winget",
            })

        # FFmpeg & FFprobe
        for label, binary in (("FFmpeg", "ffmpeg"), ("FFprobe", "ffprobe")):
            bin_path = shutil.which(binary)
            if bin_path:
                try:
                    res = subprocess.run([bin_path, "-version"], capture_output=True, text=True, timeout=5)
                    first_line = res.stdout.splitlines()[0] if res.stdout else "Available"
                    ver = first_line.split()[2] if len(first_line.split()) >= 3 else "Available"
                    deps.append({"name": label, "status": "PASS", "version": ver, "details": bin_path})
                except Exception as e:
                    deps.append({"name": label, "status": "FAIL", "version": "Error", "details": str(e)})
            else:
                deps.append({"name": label, "status": "FAIL", "version": "Not Found", "details": f"{label} on PATH"})

        # SQLite FTS5
        try:
            mem_conn = sqlite3.connect(":memory:")
            mem_conn.execute("CREATE VIRTUAL TABLE test_fts USING fts5(x);")
            mem_conn.close()
            deps.append({
                "name": "SQLite FTS5",
                "status": "PASS",
                "version": sqlite3.sqlite_version,
                "details": "Standard Library FTS5 active",
            })
        except Exception as e:
            deps.append({"name": "SQLite FTS5", "status": "FAIL", "version": "Disabled", "details": str(e)})

        # LFM3 Omni Model Files & Executable
        llama_exe = find_llama_server_executable(config.omni.server_bin)
        try:
            m_path, p_path = discover_model_files(
                config.omni.model_dir, config.omni.model_file, config.omni.mmproj_file
            )
            exe_note = f" (server: {Path(llama_exe).name})" if llama_exe else " (server: missing)"
            deps.append({
                "name": "LFM3 Omni 2B",
                "status": "PASS" if llama_exe else "WARN",
                "version": "GGUF + mmproj",
                "details": f"{m_path.name} / {p_path.name}{exe_note}",
            })
        except Exception as e:
            deps.append({
                "name": "LFM3 Omni 2B",
                "status": "WARN",
                "version": "Not Found",
                "details": str(e),
            })

        return deps

    def _query_kpis() -> Dict[str, int]:
        """Query archive KPI counts from SQLite."""
        kpis: Dict[str, int] = {
            "total_drives": 0,
            "total_assets": 0,
            "total_photos": 0,
            "total_videos": 0,
            "videos_with_audio": 0,
            "burst_hero_count": 0,
            "tagged_count": 0,
            "reel_worthy_count": 0,
        }
        with db_manager.get_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM drives")
            kpis["total_drives"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM assets WHERE ingest_status = 'ingested'")
            kpis["total_assets"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM assets WHERE media_type IN ('raw_photo', 'photo') AND ingest_status = 'ingested'")
            kpis["total_photos"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM assets WHERE media_type = 'video' AND ingest_status = 'ingested'")
            kpis["total_videos"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM assets WHERE media_type = 'video' AND has_audio = 1 AND ingest_status = 'ingested'")
            kpis["videos_with_audio"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM assets WHERE is_burst_hero = 1 AND ingest_status = 'ingested'")
            kpis["burst_hero_count"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM omni_tags")
            kpis["tagged_count"] = cur.fetchone()[0]

            cur.execute("SELECT COUNT(*) FROM omni_tags WHERE reel_worthy = 1 OR aesthetic_score >= 4")
            kpis["reel_worthy_count"] = cur.fetchone()[0]
        return kpis

    def _resolve_drive_metadata(resolved: Path) -> Tuple[Optional[str], str]:
        """Resolve volume serial and suggested drive label for a directory path."""
        serial = get_volume_serial_number(resolved)
        resolved_str = str(resolved.resolve())
        with db_manager.get_connection() as conn:
            cur = conn.cursor()

            # 1. First check if this exact folder path was already scanned and registered
            cur.execute(
                "SELECT label FROM drives WHERE mount_point_last = ? ORDER BY id DESC LIMIT 1",
                (resolved_str,),
            )
            row = cur.fetchone()
            if row:
                return serial, row["label"]

            # 2. If path is a drive root (e.g. "D:\\"), check if that root volume was registered
            is_drive_root = (
                resolved.anchor == resolved_str
                or resolved_str.endswith(":\\")
                or resolved_str.endswith(":/")
            )
            if is_drive_root and serial:
                cur.execute(
                    """
                    SELECT label FROM drives 
                    WHERE volume_serial = ? AND (mount_point_last LIKE '%:\\' OR mount_point_last LIKE '%:/')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (serial,),
                )
                row_vol = cur.fetchone()
                if row_vol:
                    return serial, row_vol["label"]

            # 3. For any new directory, generate next unique drive label (e.g. DRIVE_01, DRIVE_02...)
            cur.execute("SELECT label FROM drives")
            existing_labels = {r["label"] for r in cur.fetchall()}
            counter = len(existing_labels) + 1
            while f"DRIVE_{counter:02d}" in existing_labels:
                counter += 1
            suggested_label = f"DRIVE_{counter:02d}"

        return serial, suggested_label

    def _scan_windows_drives() -> List[Dict[str, Any]]:
        """Detect mounted Windows drives with labels, disk space, and volume serials."""
        drives: List[Dict[str, Any]] = []
        if sys.platform != "win32":
            return drives
        for letter in string.ascii_uppercase:
            drive_path = f"{letter}:\\"
            if not os.path.exists(drive_path):
                continue
            vol_name = ""
            try:
                vol_buf = ctypes.create_unicode_buffer(261)
                ctypes.windll.kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(drive_path),
                    vol_buf,
                    ctypes.sizeof(vol_buf),
                    None,
                    None,
                    None,
                    None,
                    0,
                )
                vol_name = vol_buf.value
            except Exception:
                pass

            try:
                usage = shutil.disk_usage(drive_path)
                free_gb = round(usage.free / (1024**3), 1)
                total_gb = round(usage.total / (1024**3), 1)
            except Exception:
                free_gb, total_gb = 0.0, 0.0

            serial = get_volume_serial_number(Path(drive_path))
            drives.append({
                "path": drive_path,
                "letter": f"{letter}:",
                "label": vol_name or f"Drive {letter}:",
                "volume_serial": serial,
                "free_gb": free_gb,
                "total_gb": total_gb,
            })
        return drives

    @app.get("/api/system/health")
    async def get_system_health(refresh: bool = False) -> Dict[str, Any]:
        """Component dependency check (cached after first probe unless refresh=True) and archive KPI rollups."""
        nonlocal cached_deps
        if cached_deps is None or refresh:
            cached_deps = await asyncio.to_thread(_probe_dependencies)
        kpis = await asyncio.to_thread(_query_kpis)
        return {
            "dependencies": cached_deps,
            "kpis": kpis,
        }

    picker_lock = asyncio.Lock()

    @app.post("/api/system/pick-folder")
    async def pick_folder(payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Launch topmost native Windows folder dialog and return selected path + suggested label."""
        if picker_lock.locked():
            return {"path": None, "suggested_drive_label": None, "volume_serial": None, "cancelled": True, "busy": True}

        async with picker_lock:
            initial_dir = None
            if payload and isinstance(payload, dict):
                init_val = (payload.get("initial_path") or "").strip()
                if init_val and os.path.isdir(init_val):
                    initial_dir = init_val

            def _run_picker() -> Optional[str]:
                try:
                    cmd = [sys.executable, "-m", "archive_org.ui.picker"]
                    if initial_dir:
                        cmd.append(initial_dir)

                    env = os.environ.copy()
                    src_dir = str(Path(__file__).resolve().parent.parent.parent)
                    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if "PYTHONPATH" in env else "")
                    project_root = str(Path(__file__).resolve().parent.parent.parent.parent)

                    res = subprocess.run(
                        cmd,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                        env=env,
                        cwd=project_root,
                    )
                    if res.returncode == 0 and res.stdout.strip():
                        data = json.loads(res.stdout.strip())
                        return data.get("path")
                    else:
                        logger.warning(
                            "Folder picker returned code %s. Stderr: %s, Stdout: %s",
                            res.returncode,
                            res.stderr.strip() if res.stderr else "",
                            res.stdout.strip() if res.stdout else "",
                        )
                except subprocess.TimeoutExpired:
                    logger.warning("Folder picker subprocess timed out after 60s.")
                except Exception as e:
                    logger.error("Error executing folder picker subprocess: %s", e)
                return None

            chosen_path = await asyncio.to_thread(_run_picker)
            if not chosen_path:
                return {"path": None, "suggested_drive_label": None, "volume_serial": None, "cancelled": True}

            resolved = Path(chosen_path).resolve()
            serial, suggested_label = await asyncio.to_thread(_resolve_drive_metadata, resolved)

            return {
                "path": str(resolved),
                "suggested_drive_label": suggested_label,
                "volume_serial": serial,
                "cancelled": False,
            }

    @app.post("/api/system/resolve-path")
    async def resolve_path_endpoint(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and resolve a manually typed or pasted directory path, returning drive metadata."""
        raw_path = (payload.get("path") or "").strip()
        if not raw_path:
            return {"valid": False, "error": "Path cannot be empty"}

        try:
            resolved = Path(raw_path).resolve()
        except Exception as e:
            return {"valid": False, "error": f"Invalid path syntax: {e}"}

        if not resolved.exists():
            return {"valid": False, "error": f"Path does not exist: {resolved}"}
        if not resolved.is_dir():
            return {"valid": False, "error": f"Path is not a directory: {resolved}"}

        serial, suggested_label = await asyncio.to_thread(_resolve_drive_metadata, resolved)

        return {
            "valid": True,
            "path": str(resolved),
            "suggested_drive_label": suggested_label,
            "volume_serial": serial,
        }

    @app.get("/api/system/available-drives")
    async def get_available_drives() -> Dict[str, Any]:
        """Detect and return mounted Windows drive letters with labels, space, and volume serials."""
        drives = await asyncio.to_thread(_scan_windows_drives)
        return {"drives": drives}

    @app.get("/api/system/list-dirs")
    async def list_directories(path: Optional[str] = Query(None)) -> Dict[str, Any]:
        """Fast directory listing for the instant in-browser folder picker modal."""
        skip_names = set(config.skip_directories) | {"$RECYCLE.BIN", "System Volume Information"}

        def _list_sync() -> Dict[str, Any]:
            raw = (path or "").strip()
            if not raw:
                drives = _scan_windows_drives()
                shortcuts: List[Dict[str, str]] = []
                home = Path.home()
                for label, sub in (("Home", home), ("Pictures", home / "Pictures"), ("Desktop", home / "Desktop"), ("Documents", home / "Documents")):
                    if sub.is_dir():
                        shortcuts.append({"name": label, "path": str(sub.resolve())})
                return {
                    "at_root": True,
                    "current_path": "",
                    "parent_path": None,
                    "breadcrumbs": [],
                    "drives": drives,
                    "shortcuts": shortcuts,
                    "directories": [],
                }

            try:
                target = Path(raw).resolve()
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid path: {exc}")

            if not target.exists() or not target.is_dir():
                raise HTTPException(status_code=404, detail=f"Directory not found: {raw}")

            # Build breadcrumbs from drive root to current directory
            breadcrumbs: List[Dict[str, str]] = []
            parts = target.parts
            if parts:
                acc = Path(parts[0])
                breadcrumbs.append({"name": parts[0].rstrip("\\/") or parts[0], "path": str(acc)})
                for part in parts[1:]:
                    acc = acc / part
                    breadcrumbs.append({"name": part, "path": str(acc)})

            parent = target.parent
            parent_path: Optional[str] = None if parent == target else str(parent)

            dirs: List[Dict[str, str]] = []
            try:
                with os.scandir(target) as it:
                    for entry in it:
                        name = entry.name
                        if name.startswith(".") or name.startswith("$") or name in skip_names:
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                dirs.append({"name": name, "path": entry.path})
                        except OSError:
                            continue
            except PermissionError:
                raise HTTPException(status_code=403, detail=f"Permission denied: {target}")
            except OSError as exc:
                raise HTTPException(status_code=400, detail=f"Cannot read directory: {exc}")

            dirs.sort(key=lambda d: d["name"].lower())
            return {
                "at_root": False,
                "current_path": str(target),
                "parent_path": parent_path,
                "breadcrumbs": breadcrumbs,
                "drives": [],
                "shortcuts": [],
                "directories": dirs,
            }

        return await asyncio.to_thread(_list_sync)

    @app.post("/api/system/reset-archive")
    async def reset_archive() -> Dict[str, Any]:
        """Reset archive database and thumbnail caches to a clean state. Does not touch source media."""
        def _do_reset() -> int:
            cleared_tables = 0
            with db_manager.transaction() as conn:
                cur = conn.cursor()
                cur.execute("PRAGMA foreign_keys = OFF;")
                tables_res = cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                for t in tables_res:
                    tname = t[0]
                    if not tname.startswith("sqlite_") and not tname.startswith("assets_fts_"):
                        try:
                            cur.execute(f'DELETE FROM "{tname}";')
                            cleared_tables += 1
                        except Exception as e:
                            logger.warning("Could not clear table %s: %s", tname, e)
                try:
                    cur.execute("DELETE FROM sqlite_sequence;")
                except Exception:
                    pass

            with db_manager.get_connection() as conn:
                conn.execute("VACUUM;")

            # Clear thumbnail cache
            thumb_dir = Path("data/thumb_cache").resolve()
            if thumb_dir.exists():
                for f in thumb_dir.glob("*"):
                    if f.is_file():
                        try:
                            f.unlink()
                        except Exception:
                            pass

            # Clear temp media
            tmp_dir = Path("data/tmp_media").resolve()
            if tmp_dir.exists():
                for f in tmp_dir.glob("*"):
                    try:
                        if f.is_file():
                            f.unlink()
                        elif f.is_dir():
                            shutil.rmtree(f, ignore_errors=True)
                    except Exception:
                        pass

            return cleared_tables

        count = await asyncio.to_thread(_do_reset)
        return {
            "success": True,
            "message": f"Archive reset successfully. Cleared {count} tables and purged all thumbnail caches.",
        }

    # -------------------------------------------------------------------------
    # 2. Managed LFM3 Omni Engine
    # -------------------------------------------------------------------------

    @app.get("/api/engine/status")
    async def get_engine_status() -> Dict[str, Any]:
        return await asyncio.to_thread(engine_manager.get_status)

    @app.get("/api/engine/logs")
    async def get_engine_logs(tail: int = Query(100, ge=1, le=500)) -> Dict[str, Any]:
        """Fetch recent llama-server engine logs from the ring-buffer."""
        logs = engine_manager.get_logs(tail=tail)
        return {
            "logs": logs,
            "total_buffered": len(engine_manager.logs),
            "tail": tail,
        }

    @app.post("/api/engine/start")
    async def start_engine() -> Dict[str, Any]:
        return await asyncio.to_thread(engine_manager.start)

    @app.post("/api/engine/stop")
    async def stop_engine() -> Dict[str, Any]:
        return await asyncio.to_thread(engine_manager.stop)

    @app.post("/api/engine/self-test")
    async def self_test_engine() -> Dict[str, Any]:
        return await asyncio.to_thread(engine_manager.self_test)

    # -------------------------------------------------------------------------
    # 3. Background Jobs (Scan & Tag)
    # -------------------------------------------------------------------------

    @app.post("/api/jobs/scan")
    async def trigger_scan(req: ScanJobRequest) -> Dict[str, Any]:
        ok, msg, job_id = await asyncio.to_thread(
            job_manager.start_scan_job,
            folder_path=req.folder_path,
            drive_label=req.drive_label,
            limit=req.limit,
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg, "job_id": job_id}

    @app.post("/api/jobs/tag")
    async def trigger_tag(req: TagJobRequest) -> Dict[str, Any]:
        ok, msg, job_id = await asyncio.to_thread(
            job_manager.start_tag_job,
            drive_label=req.drive_label,
            drive_root=req.drive_root,
            media_type=req.media_type,
            limit=req.limit,
            include_audio=req.include_audio,
            retry_errors=req.retry_errors,
            force_retag=req.force_retag,
        )
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": True, "message": msg, "job_id": job_id}

    @app.post("/api/jobs/stop")
    async def stop_active_job() -> Dict[str, Any]:
        ok, msg = job_manager.stop_current_job()
        return {"success": ok, "message": msg}

    @app.get("/api/jobs/current")
    async def get_current_job() -> Dict[str, Any]:
        curr = job_manager.get_current()
        return {"job": curr}

    @app.get("/api/jobs/stream")
    async def stream_job_updates() -> StreamingResponse:
        """SSE stream broadcasting real-time progress and engine logs."""
        async def event_generator() -> AsyncGenerator[str, None]:
            q = job_manager.subscribe()
            try:
                while True:
                    try:
                        # Non-blocking pull with small sleep to allow keepalive
                        data = await asyncio.to_thread(q.get, timeout=2.0)
                        yield f"data: {json.dumps(data)}\n\n"
                    except Exception:
                        # Keep connection alive
                        yield ": keepalive\n\n"
            finally:
                job_manager.unsubscribe(q)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # -------------------------------------------------------------------------
    # 3b. Workspace Scanned Files & Live Naming Feed
    # -------------------------------------------------------------------------

    def _format_file_size(size_bytes: Optional[int]) -> str:
        if not size_bytes or size_bytes <= 0:
            return "0 B"
        if size_bytes < 1024:
            return f"{size_bytes} B"
        elif size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.1f} KB"
        elif size_bytes < 1024 * 1024 * 1024:
            return f"{size_bytes / (1024 * 1024):.1f} MB"
        else:
            return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"

    def _format_metadata_summary(row: Dict[str, Any]) -> str:
        parts: List[str] = []
        w, h = row.get("width"), row.get("height")
        if w and h:
            parts.append(f"{w}x{h}")
        dur = row.get("duration_sec")
        if dur is not None and dur > 0:
            parts.append(f"{dur:.1f}s")
        fps = row.get("fps")
        if fps is not None and fps > 0:
            parts.append(f"{fps:.0f}fps")
        if row.get("has_audio"):
            codec = row.get("audio_codec")
            parts.append(f"Audio ({codec})" if codec else "Audio")
        if row.get("is_burst_hero"):
            parts.append("★ Hero")
        elif row.get("is_duplicate_of_asset_id"):
            parts.append("Duplicate")
        if not parts:
            mtype = row.get("media_type") or "file"
            parts.append(mtype.replace("_", " ").title())
        return " • ".join(parts)

    def _format_exif_summary(row: Dict[str, Any]) -> str:
        parts: List[str] = []
        cam = row.get("camera_model") or row.get("camera_make")
        if cam:
            parts.append(str(cam).strip())
        lens = row.get("lens_model")
        if lens:
            parts.append(str(lens).strip())
        focal = row.get("focal_length_mm")
        if focal:
            parts.append(f"{focal:.0f}mm")
        aperture = row.get("aperture")
        if aperture:
            parts.append(f"f/{aperture:.1f}")
        shutter = row.get("shutter_speed")
        if shutter:
            s_str = str(shutter).strip()
            parts.append(f"{s_str}s" if not s_str.endswith("s") else s_str)
        iso = row.get("iso")
        if iso:
            parts.append(f"ISO {iso}")
        lat = row.get("gps_lat")
        lon = row.get("gps_lon")
        if lat is not None and lon is not None:
            parts.append(f"GPS ({lat:.3f}, {lon:.3f})")
        return " • ".join(parts) if parts else "No EXIF"

    def _format_date_created(row: Dict[str, Any]) -> str:
        raw = row.get("file_created_at_utc") or row.get("captured_at_utc") or row.get("mtime_utc")
        if not raw:
            return "-"
        try:
            dt = datetime.fromisoformat(str(raw))
            return dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            return str(raw).replace("T", " ")[:16]

    @app.get("/api/workspace/files")
    async def get_workspace_files(
        folder_path: Optional[str] = None,
        drive_label: Optional[str] = None,
        limit: Optional[int] = Query(None, ge=1, le=2000),
    ) -> Dict[str, Any]:
        """
        Return the list of ingested files in a scanned workspace folder/drive with full metadata,
        EXIF data, and AI-generated new file name & description (blank until analyzed).
        """
        def _fetch() -> Dict[str, Any]:
            with db_manager.get_connection() as conn:
                cur = conn.cursor()
                drive_id: Optional[int] = None

                norm_path = str(Path(folder_path).resolve()) if folder_path and folder_path.strip() else None

                # 1. If folder_path is specified, find drive by mount_point_last
                if norm_path:
                    if drive_label and drive_label.strip():
                        cur.execute(
                            "SELECT id FROM drives WHERE mount_point_last = ? AND label = ? ORDER BY id DESC LIMIT 1",
                            (norm_path, drive_label.strip()),
                        )
                        row = cur.fetchone()
                        if row:
                            drive_id = row[0]
                    if drive_id is None:
                        cur.execute(
                            "SELECT id FROM drives WHERE mount_point_last = ? ORDER BY id DESC LIMIT 1",
                            (norm_path,),
                        )
                        row = cur.fetchone()
                        if row:
                            drive_id = row[0]

                # 2. If not found by folder_path, but drive_label was specified
                if drive_id is None and drive_label and drive_label.strip():
                    cur.execute("SELECT id FROM drives WHERE label = ?", (drive_label.strip(),))
                    row = cur.fetchone()
                    if row:
                        drive_id = row[0]

                if drive_id is None:
                    return {
                        "files": [],
                        "total": 0,
                        "drive_id": None,
                        "drive_label": drive_label or None,
                        "drive_root": norm_path,
                    }

                cur.execute("SELECT label, mount_point_last FROM drives WHERE id = ?", (drive_id,))
                d_row = cur.fetchone()
                d_label = d_row["label"] if d_row else ""
                d_path = d_row["mount_point_last"] if d_row else ""

                sql = """
                    SELECT 
                        a.id, a.drive_id, a.group_id, a.file_name, a.rel_path, a.ext, a.media_type,
                        a.file_size, a.file_created_at_utc, a.mtime_utc, a.captured_at_utc,
                        a.width, a.height, a.duration_sec, a.fps, a.has_audio, a.audio_codec,
                        a.is_burst_hero, a.is_duplicate_of_asset_id, a.omni_tag_status, a.custom_filename_stem, a.error_message,
                        a.camera_make, a.camera_model, a.lens_model, a.focal_length_mm,
                        a.iso, a.shutter_speed, a.aperture, a.gps_lat, a.gps_lon,
                        COALESCE(NULLIF(TRIM(a.custom_filename_stem), ''), NULLIF(TRIM(t.suggested_filename), ''), NULLIF(TRIM(ht.suggested_filename), ''), NULLIF(TRIM(dt.suggested_filename), ''), '') as suggested_filename,
                        COALESCE(t.visual_caption, ht.visual_caption, dt.visual_caption, '') as visual_caption,
                        COALESCE(t.species_common, ht.species_common, dt.species_common, '') as species_common,
                        COALESCE(dup_d.label, '') as duplicate_of_label,
                        COALESCE(dup.file_name, '') as duplicate_of_name
                    FROM assets a
                    LEFT JOIN omni_tags t ON a.id = t.asset_id
                    LEFT JOIN bursts b ON a.burst_id = b.id
                    LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
                    LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
                    LEFT JOIN assets dup ON a.is_duplicate_of_asset_id = dup.id
                    LEFT JOIN drives dup_d ON dup.drive_id = dup_d.id
                    WHERE a.drive_id = ? AND a.ingest_status = 'ingested'
                    ORDER BY a.id ASC
                """
                params: List[Any] = [drive_id]
                if limit:
                    sql += f" LIMIT {int(limit)}"

                cur.execute(sql, params)
                rows = [dict(r) for r in cur.fetchall()]

                files: List[Dict[str, Any]] = []
                for r in rows:
                    ext = r.get("ext") or ""
                    sug_stem = r.get("suggested_filename") or ""
                    new_file_name = f"{sug_stem}{ext}" if sug_stem else ""
                    caption = r.get("visual_caption") or ""

                    files.append({
                        "id": r["id"],
                        "file_name": r["file_name"],
                        "rel_path": r["rel_path"],
                        "ext": ext,
                        "media_type": r["media_type"],
                        "file_size": r["file_size"],
                        "file_size_formatted": _format_file_size(r["file_size"]),
                        "date_created": r["file_created_at_utc"] or r["captured_at_utc"] or r["mtime_utc"] or "",
                        "date_created_formatted": _format_date_created(r),
                        "metadata": {
                            "width": r["width"],
                            "height": r["height"],
                            "duration_sec": r["duration_sec"],
                            "fps": r["fps"],
                            "has_audio": bool(r["has_audio"]),
                            "audio_codec": r["audio_codec"],
                            "is_burst_hero": bool(r["is_burst_hero"]),
                            "is_duplicate": bool(r["is_duplicate_of_asset_id"]),
                            "summary": _format_metadata_summary(r),
                        },
                        "exif": {
                            "camera_make": r["camera_make"],
                            "camera_model": r["camera_model"],
                            "lens_model": r["lens_model"],
                            "focal_length_mm": r["focal_length_mm"],
                            "iso": r["iso"],
                            "shutter_speed": r["shutter_speed"],
                            "aperture": r["aperture"],
                            "gps_lat": r["gps_lat"],
                            "gps_lon": r["gps_lon"],
                            "summary": _format_exif_summary(r),
                        },
                        "suggested_stem": sug_stem,
                        "is_custom_name": bool((r.get("custom_filename_stem") or "").strip()),
                        "new_file_name": new_file_name,
                        "group_id": r["group_id"],
                        "error_message": r.get("error_message") or "",
                        "description": caption,
                        "species_common": r["species_common"],
                        "tag_status": r["omni_tag_status"],
                        "duplicate_of_label": r.get("duplicate_of_label") or "",
                        "duplicate_of_name": r.get("duplicate_of_name") or "",
                    })

                return {
                    "drive_id": drive_id,
                    "drive_label": d_label,
                    "drive_root": d_path,
                    "total": len(files),
                    "files": files,
                }

        return await asyncio.to_thread(_fetch)

    @app.post("/api/workspace/bulk-name")
    async def bulk_name_assets(req: BulkNameRequest) -> Dict[str, Any]:
        """Bulk-update custom_filename_stem via template, find/replace, affix, or reset."""
        from archive_org.organizer.rules import sanitize_path_segment

        if not req.asset_ids:
            return {"updated_count": 0, "skipped_count": 0}

        def _bulk() -> Dict[str, Any]:
            updated_count = 0
            skipped_count = 0
            seen_groups: set[int] = set()

            with db_manager.transaction() as conn:
                cur = conn.cursor()
                placeholders = ",".join("?" for _ in req.asset_ids)
                cur.execute(
                    f"""
                    SELECT
                        a.id, a.group_id, a.file_name, a.captured_at_utc, a.mtime_utc,
                        a.custom_filename_stem,
                        COALESCE(NULLIF(TRIM(t.suggested_filename), ''), NULLIF(TRIM(ht.suggested_filename), ''), NULLIF(TRIM(dt.suggested_filename), ''), '') as ai_stem,
                        COALESCE(t.species_common, ht.species_common, dt.species_common, 'unidentified') as species_common,
                        COALESCE(t.category, ht.category, dt.category, 'uncategorized') as category,
                        COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score
                    FROM assets a
                    LEFT JOIN omni_tags t ON a.id = t.asset_id
                    LEFT JOIN bursts b ON a.burst_id = b.id
                    LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
                    LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
                    WHERE a.drive_id = ? AND a.id IN ({placeholders})
                    ORDER BY (t.asset_id IS NOT NULL) DESC, a.id ASC
                    """,
                    [req.drive_id, *req.asset_ids],
                )
                rows = cur.fetchall()

                for r in rows:
                    gid = r["group_id"]
                    if gid is not None:
                        if gid in seen_groups:
                            continue
                        seen_groups.add(gid)

                    if req.mode == "reset":
                        if gid is not None:
                            cur.execute(
                                "UPDATE assets SET custom_filename_stem = NULL WHERE group_id = ?",
                                (gid,),
                            )
                        else:
                            cur.execute(
                                "UPDATE assets SET custom_filename_stem = NULL WHERE id = ?",
                                (r["id"],),
                            )
                        updated_count += 1
                        continue

                    orig_stem = Path(r["file_name"]).stem
                    ai_stem = r["ai_stem"] or orig_stem
                    current_stem = (r["custom_filename_stem"] or "").strip() or ai_stem

                    if req.mode == "template":
                        tpl = (req.template or "").strip()
                        if not tpl:
                            skipped_count += 1
                            continue

                        ts_raw = r["captured_at_utc"] or r["mtime_utc"]
                        dt = None
                        if ts_raw:
                            try:
                                dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                            except Exception:
                                dt = None
                        yyyy = f"{dt.year:04d}" if dt else "UnknownYear"
                        mm = f"{dt.month:02d}" if dt else "00"
                        dd = f"{dt.day:02d}" if dt else "00"
                        yyyymm = f"{yyyy}{mm}" if dt else "UnknownDate"
                        yyyymmdd = f"{yyyy}{mm}{dd}" if dt else "UnknownDate"
                        yyyy_mm_dd = f"{yyyy}-{mm}-{dd}" if dt else "UnknownDate"
                        score_val = int(round(r["aesthetic_score"] or 0))
                        species_val = sanitize_path_segment(r["species_common"], fallback="unidentified").lower()
                        cat_val = sanitize_path_segment(r["category"], fallback="uncategorized").lower()

                        candidate = tpl
                        for tok, val in {
                            "{suggested_filename}": ai_stem,
                            "{orig_stem}": orig_stem,
                            "{species}": species_val,
                            "{category}": cat_val,
                            "{YYYYMMDD}": yyyymmdd,
                            "{YYYYMM}": yyyymm,
                            "{YYYY-MM-DD}": yyyy_mm_dd,
                            "{YYYY}": yyyy,
                            "{score}": str(score_val),
                        }.items():
                            candidate = candidate.replace(tok, val)
                    elif req.mode == "find_replace":
                        find_txt = req.find_text or ""
                        if not find_txt:
                            skipped_count += 1
                            continue
                        candidate = re.sub(re.escape(find_txt), req.replace_text or "", current_stem, flags=re.IGNORECASE)
                    elif req.mode == "affix":
                        pre = req.prefix or ""
                        suf = req.suffix or ""
                        if not pre and not suf:
                            skipped_count += 1
                            continue
                        candidate = f"{pre}{current_stem}{suf}"
                    else:
                        skipped_count += 1
                        continue

                    sanitized = sanitize_path_segment(candidate, fallback="")[:120].rstrip("._ ")
                    if not sanitized:
                        skipped_count += 1
                        continue

                    if gid is not None:
                        cur.execute(
                            "UPDATE assets SET custom_filename_stem = ? WHERE group_id = ?",
                            (sanitized, gid),
                        )
                    else:
                        cur.execute(
                            "UPDATE assets SET custom_filename_stem = ? WHERE id = ?",
                            (sanitized, r["id"]),
                        )
                    updated_count += 1

            return {"updated_count": updated_count, "skipped_count": skipped_count}

        return await asyncio.to_thread(_bulk)

    @app.post("/api/workspace/batch-rename/preview")
    async def preview_batch_rename(req: BatchRenameRequest) -> Dict[str, Any]:
        """Dry-run in-place batch rename plan for workspace files."""
        from archive_org.organizer.planner import create_in_place_rename_plan

        def _preview() -> Dict[str, Any]:
            plan = create_in_place_rename_plan(
                db_manager,
                drive_id=req.drive_id,
                asset_ids=req.asset_ids,
            )
            return {
                "run_id": plan.run_id,
                "total_assets": plan.total_assets,
                "total_groups": plan.total_groups,
                "collisions_resolved": plan.collisions_resolved,
                "skipped_count": len(plan.skipped_assets),
                "operations": [
                    {
                        "asset_id": op.asset_id,
                        "old_name": op.old_abs_path.name,
                        "new_name": op.new_abs_path.name,
                        "old_path": str(op.old_abs_path),
                        "new_path": str(op.new_abs_path),
                        "collision_resolved": op.collision_resolved,
                    }
                    for op in plan.operations[:500]
                ],
            }

        try:
            return await asyncio.to_thread(_preview)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/workspace/batch-rename/execute")
    async def execute_batch_rename(req: BatchRenameRequest) -> Dict[str, Any]:
        """Execute in-place batch rename with two-way rename_journal for undo."""
        from archive_org.organizer.engine import RelocationEngine
        from archive_org.organizer.planner import create_in_place_rename_plan

        def _exec() -> Dict[str, Any]:
            plan = create_in_place_rename_plan(
                db_manager,
                drive_id=req.drive_id,
                asset_ids=req.asset_ids,
            )
            engine = RelocationEngine(db_manager)
            report = engine.execute_plan(plan)
            return {
                "success": report.failed_count == 0,
                "run_id": report.run_id,
                "total_planned": report.total_planned,
                "success_count": report.success_count,
                "failed_count": report.failed_count,
                "errors": report.errors,
            }

        try:
            return await asyncio.to_thread(_exec)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # -------------------------------------------------------------------------
    # 4. Media Organization & Relocation
    # -------------------------------------------------------------------------

    @app.post("/api/organize/preview")
    async def preview_organization(req: OrganizePreviewRequest) -> Dict[str, Any]:
        """Generate dry-run relocation plan with atomic stem grouping and collision detection."""
        try:
            plan = await asyncio.to_thread(
                create_organization_plan,
                db_mgr=db_manager,
                drive_id=req.drive_id,
                target_root=req.target_root,
                pattern=req.pattern,
                mode=req.mode,
                only_tagged=req.only_tagged,
                min_score=req.min_score,
                category_filter=req.category_filter,
            )
            return {
                "run_id": plan.run_id,
                "target_root": str(plan.target_root),
                "mode": plan.mode,
                "total_assets": plan.total_assets,
                "total_groups": plan.total_groups,
                "collisions_resolved": plan.collisions_resolved,
                "skipped_count": len(plan.skipped_assets),
                "sample_operations": [
                    {
                        "asset_id": op.asset_id,
                        "media_type": op.media_type,
                        "stem": op.stem,
                        "old_path": str(op.old_abs_path),
                        "new_path": str(op.new_abs_path),
                        "collision_resolved": op.collision_resolved,
                    }
                    for op in plan.operations[:50]
                ],
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/organize/execute")
    async def execute_organization(req: OrganizePreviewRequest) -> Dict[str, Any]:
        """Execute a planned reorganization with atomic two-way journaling."""
        try:
            plan = await asyncio.to_thread(
                create_organization_plan,
                db_mgr=db_manager,
                drive_id=req.drive_id,
                target_root=req.target_root,
                pattern=req.pattern,
                mode=req.mode,
                only_tagged=req.only_tagged,
                min_score=req.min_score,
                category_filter=req.category_filter,
            )
            engine = RelocationEngine(db_manager)
            report = await asyncio.to_thread(engine.execute_plan, plan)
            return {
                "success": report.failed_count == 0,
                "run_id": report.run_id,
                "mode": report.mode,
                "total_planned": report.total_planned,
                "success_count": report.success_count,
                "failed_count": report.failed_count,
                "errors": report.errors,
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.post("/api/organize/rollback")
    async def rollback_organization(req: OrganizeRollbackRequest) -> Dict[str, Any]:
        """Rollback a historical relocation run from the journal."""
        try:
            engine = RelocationEngine(db_manager)
            report = await asyncio.to_thread(engine.rollback_run, req.run_id)
            return {
                "success": report.failed_count == 0,
                "run_id": report.run_id,
                "total_to_rollback": report.total_to_rollback,
                "restored_count": report.restored_count,
                "failed_count": report.failed_count,
                "errors": report.errors,
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))

    @app.get("/api/organize/history")
    async def get_organization_history() -> Dict[str, Any]:
        """List historical relocation runs."""
        engine = RelocationEngine(db_manager)
        runs = await asyncio.to_thread(engine.list_runs)
        return {"runs": runs}

    @app.post("/api/export/xmp")
    async def export_xmp(req: ExportXmpRequest) -> Dict[str, Any]:
        """Write non-destructive .xmp sidecars alongside tagged photos/RAWs."""
        from archive_org.export.exporters import export_xmp_sidecars

        try:
            return await asyncio.to_thread(
                export_xmp_sidecars,
                db_manager,
                drive_id=req.drive_id,
                only_tagged=req.only_tagged,
            )
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/export/highlights.csv")
    async def export_highlights_csv(
        drive_label: Optional[str] = None,
        min_score: Optional[int] = None,
    ) -> Response:
        """Download DaVinci Resolve / NLE video highlights CSV."""
        from archive_org.export.exporters import build_video_highlights_csv

        csv_text = await asyncio.to_thread(
            build_video_highlights_csv,
            db_manager,
            drive_label=drive_label or None,
            min_score=min_score,
        )
        return Response(
            content=csv_text.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="foldy_video_highlights.csv"'},
        )

    @app.get("/api/cleanup/candidates")
    async def get_cleanup_candidates(drive_id: int) -> Dict[str, Any]:
        """List exact duplicates and burst non-heroes eligible for safe quarantine."""
        def _fetch() -> Dict[str, Any]:
            with db_manager.get_connection() as conn:
                cur = conn.cursor()
                dups = [
                    dict(r)
                    for r in cur.execute(
                        """
                        SELECT a.id, a.file_name, a.rel_path, a.file_size,
                               COALESCE(orig_d.label, '') as original_drive_label,
                               COALESCE(orig.file_name, '') as original_file_name
                        FROM assets a
                        LEFT JOIN assets orig ON a.is_duplicate_of_asset_id = orig.id
                        LEFT JOIN drives orig_d ON orig.drive_id = orig_d.id
                        WHERE a.drive_id = ?
                          AND a.ingest_status = 'ingested'
                          AND a.is_duplicate_of_asset_id IS NOT NULL
                          AND a.rel_path NOT LIKE '_Foldy_Quarantine/%'
                        ORDER BY a.id ASC
                        """,
                        (drive_id,),
                    ).fetchall()
                ]
                non_heroes = [
                    dict(r)
                    for r in cur.execute(
                        """
                        SELECT a.id, a.file_name, a.rel_path, a.file_size, a.sharpness_score,
                               COALESCE(hero.file_name, '') as hero_file_name,
                               hero.sharpness_score as hero_sharpness_score
                        FROM assets a
                        LEFT JOIN bursts b ON a.burst_id = b.id
                        LEFT JOIN assets hero ON b.hero_asset_id = hero.id
                        WHERE a.drive_id = ?
                          AND a.ingest_status = 'ingested'
                          AND a.burst_id IS NOT NULL
                          AND a.is_burst_hero = 0
                          AND a.rel_path NOT LIKE '_Foldy_Quarantine/%'
                        ORDER BY a.id ASC
                        """,
                        (drive_id,),
                    ).fetchall()
                ]
                return {
                    "duplicates": dups,
                    "duplicate_bytes": sum(int(d.get("file_size") or 0) for d in dups),
                    "burst_non_heroes": non_heroes,
                    "non_hero_bytes": sum(int(n.get("file_size") or 0) for n in non_heroes),
                }

        return await asyncio.to_thread(_fetch)

    @app.post("/api/cleanup/quarantine")
    async def execute_quarantine(req: QuarantineRequest) -> Dict[str, Any]:
        """Preview or execute reversible quarantine of duplicates or burst non-heroes."""
        from archive_org.organizer.planner import create_quarantine_plan

        def _run() -> Dict[str, Any]:
            plan = create_quarantine_plan(
                db_manager,
                drive_id=req.drive_id,
                target_type=req.target_type,
                asset_ids=req.asset_ids,
            )
            sample_ops = [
                {
                    "asset_id": op.asset_id,
                    "old_path": str(op.old_abs_path),
                    "new_path": str(op.new_abs_path),
                    "collision_resolved": op.collision_resolved,
                }
                for op in plan.operations[:50]
            ]
            if req.dry_run:
                return {
                    "dry_run": True,
                    "run_id": plan.run_id,
                    "total_assets": plan.total_assets,
                    "total_groups": plan.total_groups,
                    "sample_operations": sample_ops,
                }
            engine = RelocationEngine(db_manager)
            report = engine.execute_plan(plan)
            return {
                "dry_run": False,
                "success": report.failed_count == 0,
                "run_id": report.run_id,
                "total_planned": report.total_planned,
                "success_count": report.success_count,
                "failed_count": report.failed_count,
                "errors": report.errors,
                "sample_operations": sample_ops,
            }

        try:
            return await asyncio.to_thread(_run)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # -------------------------------------------------------------------------
    # 5. Drives Management
    # -------------------------------------------------------------------------

    @app.get("/api/drives")
    async def list_drives() -> Dict[str, Any]:
        """Lists registered drives with asset counts, sizes, duplicate savings, and burst compression."""
        def _query() -> Dict[str, Any]:
            drives_list: List[Dict[str, Any]] = []

            with db_manager.get_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT 
                        d.id, d.label, d.volume_serial, d.mount_point_last, d.first_scanned_at, d.last_scanned_at,
                        COUNT(a.id) as total_assets,
                        COALESCE(SUM(a.file_size), 0) as total_bytes,
                        SUM(CASE WHEN a.media_type = 'raw_photo' THEN 1 ELSE 0 END) as raw_count,
                        SUM(CASE WHEN a.media_type = 'photo' THEN 1 ELSE 0 END) as photo_count,
                        SUM(CASE WHEN a.media_type = 'video' THEN 1 ELSE 0 END) as video_count,
                        SUM(CASE WHEN a.is_duplicate_of_asset_id IS NOT NULL THEN 1 ELSE 0 END) as duplicate_count,
                        COALESCE(SUM(CASE WHEN a.is_duplicate_of_asset_id IS NOT NULL THEN a.file_size ELSE 0 END), 0) as duplicate_bytes,
                        SUM(CASE WHEN a.is_burst_hero = 1 THEN 1 ELSE 0 END) as hero_count,
                        COALESCE(b.bursts_count, 0) as bursts_count
                    FROM drives d
                    LEFT JOIN assets a ON d.id = a.drive_id AND a.ingest_status = 'ingested'
                    LEFT JOIN (SELECT drive_id, COUNT(*) as bursts_count FROM bursts GROUP BY drive_id) b ON d.id = b.drive_id
                    GROUP BY d.id
                    ORDER BY d.id ASC
                    """
                )
                rows = cur.fetchall()

                for r in rows:
                    drive_id = r["id"]
                    mount_last = r["mount_point_last"]
                    is_mounted = bool(mount_last and os.path.exists(mount_last))

                    total_assets = r["total_assets"] or 0
                    hero_count = r["hero_count"] or 0
                    burst_savings = f"{(total_assets - hero_count)} non-heroes grouped" if total_assets > hero_count else "0"

                    drives_list.append({
                        "id": drive_id,
                        "label": r["label"],
                        "volume_serial": r["volume_serial"],
                        "mount_point_last": mount_last,
                        "first_scanned_at": r["first_scanned_at"],
                        "last_scanned_at": r["last_scanned_at"],
                        "is_mounted": is_mounted,
                        "total_assets": total_assets,
                        "total_bytes": r["total_bytes"],
                        "raw_count": r["raw_count"] or 0,
                        "photo_count": r["photo_count"] or 0,
                        "video_count": r["video_count"] or 0,
                        "duplicate_count": r["duplicate_count"] or 0,
                        "duplicate_bytes": r["duplicate_bytes"],
                        "bursts_count": r["bursts_count"],
                        "hero_count": hero_count,
                        "burst_savings": burst_savings,
                    })

            return {"drives": drives_list}

        return await asyncio.to_thread(_query)

    # -------------------------------------------------------------------------
    # 5. Archive Explorer & Asset Detail
    # -------------------------------------------------------------------------

    @app.get("/api/assets")
    async def get_assets(
        q: Optional[str] = None,
        drive_label: Optional[str] = None,
        category: Optional[str] = None,
        media_type: Optional[str] = None,
        min_score: Optional[int] = None,
        reel_worthy: Optional[bool] = None,
        has_audio: Optional[bool] = None,
        tag_status: Optional[str] = None,
        sort: str = "captured_desc",
        page: int = Query(1, ge=1),
        page_size: int = Query(48, ge=1, le=200),
    ) -> Dict[str, Any]:
        """Query archive assets with search, filters, pagination, and zero-compute tag inheritance."""
        sql_base = """
            FROM assets a
            JOIN drives d ON a.drive_id = d.id
            LEFT JOIN omni_tags t ON a.id = t.asset_id
            LEFT JOIN bursts b ON a.burst_id = b.id
            LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
            LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
            WHERE a.ingest_status = 'ingested'
        """
        where_clauses: List[str] = []
        params: List[Any] = []

        if q and q.strip():
            sanitized_q = sanitize_fts5_query(q)
            if sanitized_q:
                where_clauses.append("""
                    a.id IN (
                        SELECT CAST(asset_id AS INTEGER)
                        FROM assets_fts
                        WHERE assets_fts MATCH ?
                    )
                """)
                params.append(sanitized_q)

        if drive_label:
            where_clauses.append("d.label = ?")
            params.append(drive_label)

        if category:
            where_clauses.append("LOWER(COALESCE(t.category, ht.category, dt.category, '')) = ?")
            params.append(category.lower())

        if media_type:
            if media_type == "photo":
                where_clauses.append("a.media_type IN ('raw_photo', 'photo')")
            elif media_type == "video":
                where_clauses.append("a.media_type = 'video'")
            else:
                where_clauses.append("a.media_type = ?")
                params.append(media_type)

        if min_score is not None:
            where_clauses.append("COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) >= ?")
            params.append(min_score)

        if reel_worthy is not None:
            val = 1 if reel_worthy else 0
            where_clauses.append("COALESCE(t.reel_worthy, ht.reel_worthy, dt.reel_worthy, 0) = ?")
            params.append(val)

        if has_audio is not None:
            val = 1 if has_audio else 0
            where_clauses.append("a.has_audio = ?")
            params.append(val)

        if tag_status:
            where_clauses.append("a.omni_tag_status = ?")
            params.append(tag_status)

        if where_clauses:
            sql_base += " AND " + " AND ".join(where_clauses)

        # Count total matching
        count_sql = f"SELECT COUNT(*) {sql_base}"

        # Sorting logic
        order_clause = "ORDER BY a.captured_at_utc DESC NULLS LAST, a.id DESC"
        if sort == "score_desc":
            order_clause = "ORDER BY COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) DESC, a.id DESC"
        elif sort == "newest_tagged":
            order_clause = "ORDER BY COALESCE(t.tagged_at, ht.tagged_at, dt.tagged_at, '') DESC, a.id DESC"

        offset = (page - 1) * page_size
        select_sql = f"""
            SELECT 
                a.id, a.drive_id, d.label as drive_label, a.rel_path, a.file_name, a.media_type,
                a.file_size, a.captured_at_utc, a.camera_make, a.camera_model, a.lens_model,
                a.focal_length_mm, a.duration_sec, a.has_audio, a.is_burst_hero, a.burst_id,
                a.is_duplicate_of_asset_id, a.omni_tag_status,
                COALESCE(t.species_common, ht.species_common, dt.species_common, 'Untagged') as species_common,
                COALESCE(t.species_confidence, ht.species_confidence, dt.species_confidence, 0.0) as species_confidence,
                COALESCE(t.category, ht.category, dt.category, 'unknown') as category,
                COALESCE(t.behavior, ht.behavior, dt.behavior, '') as behavior,
                COALESCE(t.lighting_mood, ht.lighting_mood, dt.lighting_mood, '') as lighting_mood,
                COALESCE(t.shot_framing, ht.shot_framing, dt.shot_framing, '') as shot_framing,
                COALESCE(t.aesthetic_score, ht.aesthetic_score, dt.aesthetic_score, 0) as aesthetic_score,
                COALESCE(t.reel_worthy, ht.reel_worthy, dt.reel_worthy, 0) as reel_worthy,
                COALESCE(t.visual_caption, ht.visual_caption, dt.visual_caption, '') as visual_caption,
                COALESCE(t.audio_summary, ht.audio_summary, dt.audio_summary, '') as audio_summary,
                COALESCE(NULLIF(TRIM(a.custom_filename_stem), ''), NULLIF(TRIM(t.suggested_filename), ''), NULLIF(TRIM(ht.suggested_filename), ''), NULLIF(TRIM(dt.suggested_filename), ''), '') as suggested_filename,
                a.ext,
                CASE 
                    WHEN t.species_common IS NOT NULL THEN 'direct'
                    WHEN ht.species_common IS NOT NULL THEN 'burst_hero'
                    WHEN dt.species_common IS NOT NULL THEN 'duplicate'
                    ELSE 'none'
                END as tag_source
            {sql_base}
            {order_clause}
            LIMIT ? OFFSET ?
        """

        items: List[Dict[str, Any]] = []
        total_count = 0

        with db_manager.get_connection() as conn:
            cur = conn.cursor()
            try:
                cur.execute(count_sql, params)
                total_count = cur.fetchone()[0]

                cur.execute(select_sql, params + [page_size, offset])
                rows = cur.fetchall()
            except sqlite3.OperationalError as e:
                logger.warning(f"Error querying assets: {e}")
                rows = []
                total_count = 0

            for r in rows:
                items.append({
                    "id": r["id"],
                    "drive_id": r["drive_id"],
                    "drive_label": r["drive_label"],
                    "rel_path": r["rel_path"],
                    "file_name": r["file_name"],
                    "media_type": r["media_type"],
                    "file_size": r["file_size"],
                    "captured_at_utc": r["captured_at_utc"],
                    "camera_make": r["camera_make"],
                    "camera_model": r["camera_model"],
                    "lens_model": r["lens_model"],
                    "focal_length_mm": r["focal_length_mm"],
                    "duration_sec": r["duration_sec"],
                    "has_audio": bool(r["has_audio"]),
                    "is_burst_hero": bool(r["is_burst_hero"]),
                    "burst_id": r["burst_id"],
                    "is_duplicate_of_asset_id": r["is_duplicate_of_asset_id"],
                    "omni_tag_status": r["omni_tag_status"],
                    "species_common": r["species_common"],
                    "species_confidence": r["species_confidence"],
                    "category": r["category"],
                    "behavior": r["behavior"],
                    "lighting_mood": r["lighting_mood"],
                    "shot_framing": r["shot_framing"],
                    "aesthetic_score": r["aesthetic_score"],
                    "reel_worthy": bool(r["reel_worthy"]),
                    "visual_caption": r["visual_caption"],
                    "audio_summary": r["audio_summary"],
                    "suggested_filename": r["suggested_filename"],
                    "new_file_name": f"{r['suggested_filename']}{r.get('ext') or ''}" if r["suggested_filename"] else "",
                    "tag_source": r["tag_source"],
                })

        total_pages = math.ceil(total_count / page_size) if total_count > 0 else 1

        return {
            "items": items,
            "total": total_count,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    @app.patch("/api/assets/{asset_id}/filename")
    async def update_asset_filename(asset_id: int, req: UpdateFilenameRequest) -> Dict[str, Any]:
        """Save or clear a user-edited custom filename stem (synchronized across group_id)."""
        from archive_org.organizer.rules import sanitize_path_segment

        def _update() -> Dict[str, Any]:
            with db_manager.transaction() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    SELECT a.id, a.group_id, a.ext, a.is_duplicate_of_asset_id, a.burst_id,
                           COALESCE(NULLIF(TRIM(t.suggested_filename), ''), NULLIF(TRIM(ht.suggested_filename), ''), NULLIF(TRIM(dt.suggested_filename), ''), '') as ai_stem
                    FROM assets a
                    LEFT JOIN omni_tags t ON a.id = t.asset_id
                    LEFT JOIN bursts b ON a.burst_id = b.id
                    LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
                    LEFT JOIN omni_tags dt ON a.is_duplicate_of_asset_id = dt.asset_id
                    WHERE a.id = ?
                    """,
                    (asset_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Asset not found")

                ext = row["ext"] or ""
                raw = (req.new_stem or "").strip()

                if not raw:
                    custom_val: Optional[str] = None
                    effective_stem = row["ai_stem"] or ""
                else:
                    if ext and raw.lower().endswith(ext.lower()):
                        raw = raw[: -len(ext)]
                    sanitized = sanitize_path_segment(raw, fallback="")[:120].rstrip("._ ")
                    if not sanitized:
                        raise HTTPException(
                            status_code=400,
                            detail="Filename contains no valid characters after sanitization.",
                        )
                    custom_val = sanitized
                    effective_stem = sanitized

                if row["group_id"] is not None:
                    cur.execute(
                        "UPDATE assets SET custom_filename_stem = ? WHERE group_id = ?",
                        (custom_val, row["group_id"]),
                    )
                else:
                    cur.execute(
                        "UPDATE assets SET custom_filename_stem = ? WHERE id = ?",
                        (custom_val, asset_id),
                    )

                return {
                    "asset_id": asset_id,
                    "custom_filename_stem": custom_val or "",
                    "effective_stem": effective_stem,
                    "ext": ext,
                    "new_file_name": f"{effective_stem}{ext}" if effective_stem else "",
                    "is_custom": custom_val is not None,
                }

        return await asyncio.to_thread(_update)

    @app.post("/api/assets/{asset_id}/retag")
    async def retag_single_asset(
        asset_id: int,
        req: Optional[RetagAssetRequest] = None,
    ) -> Dict[str, Any]:
        """Run multimodal tagging on a single asset on demand."""
        curr = job_manager.get_current()
        if curr and curr.get("status") in ("running", "stopping"):
            raise HTTPException(
                status_code=409,
                detail="A background job is currently running. Please wait or stop it first.",
            )
        status = await asyncio.to_thread(engine_manager.get_status)
        if not status.get("reachable"):
            raise HTTPException(
                status_code=400,
                detail="LFM3 Omni Engine is not reachable. Start it before re-tagging.",
            )

        include_audio = req.include_audio if req else True
        from archive_org.vision.pipeline import OmniVisionAgent

        agent = OmniVisionAgent(db_manager, config)
        try:
            result = await asyncio.to_thread(
                agent.tag_single_asset,
                asset_id=asset_id,
                no_audio=not include_audio,
            )
            return {"success": True, **result}
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/assets/{asset_id}")
    async def get_asset_detail(asset_id: int) -> Dict[str, Any]:
        """Fetch complete asset metadata, EXIF, video stream info, tags, segments, and burst peers."""
        with db_manager.get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT a.*, d.label as drive_label, d.mount_point_last, d.volume_serial
                FROM assets a
                JOIN drives d ON a.drive_id = d.id
                WHERE a.id = ?
                """,
                (asset_id,),
            )
            asset_row = cur.fetchone()
            if not asset_row:
                raise HTTPException(status_code=404, detail="Asset not found")

            # Check drive mount status
            mount_point = asset_row["mount_point_last"]
            is_mounted = bool(mount_point and os.path.exists(mount_point))

            # Direct tags
            cur.execute("SELECT * FROM omni_tags WHERE asset_id = ?", (asset_id,))
            tag_row = cur.fetchone()
            omni_tag_dict = dict(tag_row) if tag_row else None

            # Effective inherited tags if direct tags absent
            effective_tag_dict = omni_tag_dict
            tag_source = "direct" if omni_tag_dict else "none"

            if not omni_tag_dict:
                # Check burst hero
                if asset_row["burst_id"]:
                    cur.execute(
                        """
                        SELECT t.* FROM omni_tags t
                        JOIN bursts b ON b.hero_asset_id = t.asset_id
                        WHERE b.id = ?
                        """,
                        (asset_row["burst_id"],),
                    )
                    hero_tag_row = cur.fetchone()
                    if hero_tag_row:
                        effective_tag_dict = dict(hero_tag_row)
                        tag_source = "burst_hero"

                # Check canonical duplicate
                if not effective_tag_dict and asset_row["is_duplicate_of_asset_id"]:
                    cur.execute(
                        "SELECT * FROM omni_tags WHERE asset_id = ?",
                        (asset_row["is_duplicate_of_asset_id"],),
                    )
                    dup_tag_row = cur.fetchone()
                    if dup_tag_row:
                        effective_tag_dict = dict(dup_tag_row)
                        tag_source = "duplicate"

            # Parse audio_events_json if present
            if effective_tag_dict and effective_tag_dict.get("audio_events_json"):
                try:
                    effective_tag_dict["audio_events"] = json.loads(
                        effective_tag_dict["audio_events_json"]
                    )
                except Exception:
                    effective_tag_dict["audio_events"] = []

            # Video segments
            cur.execute(
                "SELECT * FROM video_segments WHERE asset_id = ? ORDER BY start_sec ASC",
                (asset_id,),
            )
            segments = [dict(s) for s in cur.fetchall()]

            # Burst siblings
            burst_siblings: List[Dict[str, Any]] = []
            if asset_row["burst_id"]:
                cur.execute(
                    """
                    SELECT id, file_name, media_type, is_burst_hero, sharpness_score, captured_at_utc
                    FROM assets
                    WHERE burst_id = ?
                    ORDER BY captured_at_utc ASC, id ASC
                    """,
                    (asset_row["burst_id"],),
                )
                burst_siblings = [dict(s) for s in cur.fetchall()]

            # Duplicates
            duplicates: List[Dict[str, Any]] = []
            cur.execute(
                """
                SELECT a.id, a.file_name, a.media_type, a.rel_path, d.label as drive_label
                FROM assets a
                JOIN drives d ON a.drive_id = d.id
                WHERE a.is_duplicate_of_asset_id = ?
                """,
                (asset_id,),
            )
            duplicates = [dict(d) for d in cur.fetchall()]

            data = dict(asset_row)
            data["is_mounted"] = is_mounted
            data["omni_tags"] = omni_tag_dict
            data["effective_tags"] = effective_tag_dict
            data["tag_source"] = tag_source
            data["video_segments"] = segments
            data["burst_siblings"] = burst_siblings
            data["duplicates"] = duplicates

            return data

    # -------------------------------------------------------------------------
    # 6. Media Streaming & OS Reveal
    # -------------------------------------------------------------------------

    @app.get("/api/media/{asset_id}/thumb")
    async def get_media_thumbnail(asset_id: int) -> Response:
        """Serve 480px JPEG thumbnail or SVG placeholder for offline drive."""
        thumb_path, found = await asyncio.to_thread(media_manager.get_or_generate_thumbnail, asset_id)
        if found and thumb_path and thumb_path.is_file():
            return FileResponse(
                thumb_path,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(content=PLACEHOLDER_SVG, media_type="image/svg+xml")

    @app.get("/api/media/{asset_id}/preview")
    async def get_media_preview(asset_id: int) -> Response:
        """Serve 1600px high-res JPEG preview for photo lightbox."""
        prev_path, found = await asyncio.to_thread(media_manager.get_or_generate_preview, asset_id)
        if found and prev_path and prev_path.is_file():
            return FileResponse(
                prev_path,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return Response(content=PLACEHOLDER_SVG, media_type="image/svg+xml")

    @app.get("/api/media/{asset_id}/video")
    async def stream_media_video(asset_id: int) -> FileResponse:
        """Stream video with native HTTP Range support for HTML5 video player."""
        abs_path, mtype = media_manager.resolve_asset_abs_path(asset_id)
        if not abs_path or not abs_path.is_file():
            raise HTTPException(status_code=404, detail="Video file not accessible on disk.")

        # Determine mime type
        ext = abs_path.suffix.lower()
        mime_map = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
            ".mkv": "video/x-matroska",
            ".avi": "video/x-msvideo",
            ".mxf": "application/mxf",
        }
        media_type = mime_map.get(ext, "video/mp4")

        return FileResponse(
            abs_path,
            media_type=media_type,
            headers={"Accept-Ranges": "bytes"},
        )

    @app.post("/api/media/{asset_id}/reveal")
    async def reveal_asset(asset_id: int) -> Dict[str, Any]:
        """Reveal file in native Windows File Explorer."""
        ok, res = await asyncio.to_thread(media_manager.reveal_in_explorer, asset_id)
        if not ok:
            raise HTTPException(status_code=400, detail=res)
        return {"success": True, "path": res}

    return app


# Default app instance for uvicorn
app = create_app()
