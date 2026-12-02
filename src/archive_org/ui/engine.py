"""Managed llama-server controller (Start / Stop / Status / Logs / Self-Test)."""

from __future__ import annotations

import base64
from collections import deque
import io
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import wave

import numpy as np
from PIL import Image

from archive_org.config import AppConfig, OmniConfig
from archive_org.vision.client import OmniClient
from archive_org.vision.prep import PreparedFrame
from archive_org.vision.server import (
    build_llama_server_cmd,
    build_llama_server_env,
    check_server_health,
    discover_model_files,
    find_llama_server_executable,
    parse_host_and_port,
    probe_gpu_devices,
)


class EngineManager:
    """Manages local llama-server subprocess lifecycle and diagnostics."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.process: Optional[subprocess.Popen] = None
        self.logs: deque[str] = deque(maxlen=500)
        self._lock = threading.Lock()
        self._reader_thread: Optional[threading.Thread] = None
        self._cached_models: Optional[Tuple[str, str]] = None
        self._models_checked_at: float = 0.0
        self.compute_device: str = "Unknown"
        self.gpu_devices: List[str] = []

    def get_logs(self, tail: int = 100) -> List[str]:
        """Return the most recent `tail` log lines from the in-memory ring-buffer."""
        with self._lock:
            if tail <= 0 or tail >= len(self.logs):
                return list(self.logs)
            return list(self.logs)[-tail:]

    def is_managed_running(self) -> bool:
        """Check if subprocess started by this manager is still alive."""
        with self._lock:
            if self.process is None:
                return False
            return self.process.poll() is None

    def _read_output(self, proc: subprocess.Popen) -> None:
        """Background thread reader for stdout/stderr."""
        try:
            if proc.stdout is None:
                return
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                stripped = line.strip()
                if stripped:
                    with self._lock:
                        self.logs.append(stripped)
        except Exception:
            pass

    def get_status(self) -> Dict[str, Any]:
        """Check if llama-server is reachable and return state + recent logs."""
        omni_cfg = self.config.omni
        reachable, details = check_server_health(omni_cfg.server_url, timeout_sec=0.5)

        now = time.monotonic()
        if self._cached_models is None or (now - self._models_checked_at) > 30.0:
            model_name = ""
            mmproj_name = ""
            try:
                m_path, p_path = discover_model_files(
                    omni_cfg.model_dir, omni_cfg.model_file, omni_cfg.mmproj_file
                )
                model_name = m_path.name
                mmproj_name = p_path.name
            except Exception:
                pass
            self._cached_models = (model_name, mmproj_name)
            self._models_checked_at = now

        model_name, mmproj_name = self._cached_models

        # Detect GPU if not already probed
        if not self.gpu_devices:
            exe = find_llama_server_executable(omni_cfg.server_bin)
            if exe:
                env = build_llama_server_env(exe)
                self.gpu_devices = probe_gpu_devices(exe, env)
                if self.gpu_devices:
                    self.compute_device = f"GPU ({self.gpu_devices[0]})"
                else:
                    self.compute_device = "CPU (No GPU device detected)"

        with self._lock:
            recent_logs = list(self.logs)

        return {
            "reachable": reachable,
            "details": details,
            "managed_by_ui": self.is_managed_running(),
            "server_url": omni_cfg.server_url,
            "model_file": model_name,
            "mmproj_file": mmproj_name,
            "compute_device": self.compute_device,
            "gpu_devices": self.gpu_devices,
            "logs": recent_logs,
        }

    def start(self) -> Dict[str, Any]:
        """Launch llama-server as a managed background subprocess and poll /health."""
        omni_cfg = self.config.omni
        reachable, _ = check_server_health(omni_cfg.server_url, timeout_sec=1.5)
        if reachable:
            return {
                "success": True,
                "message": f"Engine is already running at {omni_cfg.server_url}",
                "already_running": True,
            }

        try:
            m_path, p_path = discover_model_files(
                omni_cfg.model_dir, omni_cfg.model_file, omni_cfg.mmproj_file
            )
        except Exception as e:
            return {
                "success": False,
                "message": f"Could not locate model files: {e}",
            }

        host, port = parse_host_and_port(omni_cfg.server_url)

        exe = find_llama_server_executable(omni_cfg.server_bin)
        if not exe:
            return {
                "success": False,
                "message": (
                    "llama-server executable not found on PATH or common installation locations. "
                    "Ensure llama.cpp is installed in C:\\tools\\llama.cpp."
                ),
            }

        env = build_llama_server_env(exe)
        gpu_list = probe_gpu_devices(exe, env)
        if gpu_list:
            self.gpu_devices = gpu_list
            self.compute_device = f"GPU ({gpu_list[0]})"
        else:
            self.compute_device = "CPU (No GPU device detected)"

        cmd = [
            exe,
            "-m",
            str(m_path),
            "--mmproj",
            str(p_path),
            "--reasoning",
            "off",
            "--jinja",
            "-ngl",
            str(omni_cfg.gpu_layers),
            "-c",
            str(omni_cfg.context_size),
            "--host",
            host,
            "--port",
            str(port),
        ]

        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP

        work_dir = str(Path(exe).parent)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                cwd=work_dir,
                env=env,
            )
        except FileNotFoundError:
            return {
                "success": False,
                "message": "llama-server executable not found on PATH. Ensure llama.cpp is installed.",
            }
        except Exception as e:
            return {
                "success": False,
                "message": f"Failed to spawn llama-server: {e}",
            }

        with self._lock:
            self.process = proc
            self.logs.clear()
            self.logs.append(f"[Engine] Starting llama-server on {host}:{port}...")

        # Start output reader thread
        self._reader_thread = threading.Thread(
            target=self._read_output, args=(proc,), daemon=True
        )
        self._reader_thread.start()

        # Poll health for up to 25 seconds
        start_wait = time.perf_counter()
        while time.perf_counter() - start_wait < 25.0:
            if proc.poll() is not None:
                with self._lock:
                    recent = "\n".join(list(self.logs)[-10:])
                return {
                    "success": False,
                    "message": f"llama-server exited prematurely with code {proc.returncode}.\n{recent}",
                }
            is_healthy, _ = check_server_health(omni_cfg.server_url, timeout_sec=1.0)
            if is_healthy:
                with self._lock:
                    self.logs.append("[Engine] llama-server is healthy and operational.")
                return {
                    "success": True,
                    "message": f"llama-server started successfully at {omni_cfg.server_url}",
                }
            time.sleep(0.5)

        return {
            "success": False,
            "message": "llama-server started but timed out waiting for /health (still loading weights).",
        }

    @staticmethod
    def _find_external_llama_server_pids(port: int) -> List[int]:
        """Find running llama-server PIDs (matching port when specified in cmdline)."""
        pids: List[int] = []
        if sys.platform == "win32":
            ps_cmd = (
                "Get-CimInstance Win32_Process -Filter \"Name = 'llama-server.exe'\" "
                "| ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
            )
            try:
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                fallback_pids: List[int] = []
                for line in (res.stdout or "").splitlines():
                    line = line.strip()
                    if "|" not in line:
                        continue
                    pid_str, cmdline = line.split("|", 1)
                    try:
                        pid = int(pid_str.strip())
                    except ValueError:
                        continue
                    if f"--port {port}" in cmdline or f"--port={port}" in cmdline:
                        pids.append(pid)
                    else:
                        fallback_pids.append(pid)
                if not pids:
                    pids = fallback_pids
            except Exception:
                pass
        else:
            try:
                res = subprocess.run(
                    ["pgrep", "-f", f"llama-server.*--port[= ]{port}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                for line in (res.stdout or "").splitlines():
                    try:
                        pids.append(int(line.strip()))
                    except ValueError:
                        continue
            except Exception:
                pass
        return pids

    def stop(self) -> Dict[str, Any]:
        """Gracefully terminate managed or external llama-server subprocesses."""
        with self._lock:
            proc = self.process
            self.process = None

        stopped_any = False
        try:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            capture_output=True,
                            check=False,
                        )
                    else:
                        proc.kill()
                    proc.wait(timeout=2.0)
                stopped_any = True

            # Also check for an orphaned/external llama-server still holding the port/GPU
            _, port = parse_host_and_port(self.config.omni.server_url)
            reachable, _ = check_server_health(self.config.omni.server_url, timeout_sec=0.5)
            if reachable or not stopped_any:
                ext_pids = self._find_external_llama_server_pids(port)
                if proc is not None:
                    ext_pids = [p for p in ext_pids if p != proc.pid]
                for pid in ext_pids:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(pid)],
                            capture_output=True,
                            check=False,
                        )
                    else:
                        os.kill(pid, signal.SIGTERM)
                    stopped_any = True
                    with self._lock:
                        self.logs.append(f"[Engine] Stopped external llama-server (PID {pid}).")

            if not stopped_any:
                return {"success": True, "message": "No managed engine was running."}

            with self._lock:
                self.logs.append("[Engine] llama-server stopped.")
            return {"success": True, "message": "llama-server stopped successfully."}
        except Exception as e:
            return {"success": False, "message": f"Error stopping llama-server: {e}"}

    def self_test(self) -> Dict[str, Any]:
        """Run Phase 2 multimodal smoke test (vision + audio + JSON schema)."""
        omni_cfg = self.config.omni
        is_healthy, msg = check_server_health(omni_cfg.server_url, timeout_sec=2.0)
        if not is_healthy:
            return {
                "passed": False,
                "message": f"llama-server is not reachable at {omni_cfg.server_url}: {msg}",
                "latency_ms": 0.0,
            }

        # Generate in-memory synthetic test image (64x64 green patch)
        img = Image.new("RGB", (64, 64), color=(34, 139, 34))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        img_bytes = buf.getvalue()
        b64_img = base64.b64encode(img_bytes).decode("ascii")

        # Generate 1s 16kHz sine wave audio
        t = np.linspace(0, 1.0, 16000, endpoint=False)
        audio_samples = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
        wbuf = io.BytesIO()
        with wave.open(wbuf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(audio_samples.tobytes())
        b64_audio = base64.b64encode(wbuf.getvalue()).decode("ascii")

        frame = PreparedFrame(timestamp_sec=0.0, image_bytes=img_bytes, b64_data=b64_img)

        try:
            with OmniClient(omni_cfg) as client:
                tag, raw_json, metrics = client.generate_tags(
                    system_prompt="You are an expert wildlife tagger. Return strictly JSON.",
                    user_prompt="Analyze this sample image and audio track.",
                    frames=[frame],
                    audio_b64=b64_audio,
                )
            latency = float(metrics.get("latency_ms", 0.0))
            audio_used = bool(metrics.get("audio_included", False))
            audio_str = "Audio Accepted" if audio_used else "Vision-Only Fallback"
            summary_msg = f"Passed schema validation ({tag.species_common}, score {tag.aesthetic_score}/5). {audio_str}."

            return {
                "passed": True,
                "message": summary_msg,
                "latency_ms": round(latency, 1),
                "species": tag.species_common,
                "aesthetic_score": tag.aesthetic_score,
                "audio_included": audio_used,
            }
        except Exception as e:
            return {
                "passed": False,
                "message": f"Self-test failed: {e}",
                "latency_ms": 0.0,
            }
