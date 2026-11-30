"""GGUF/mmproj auto-discovery, llama-server launch command builder, and health checks."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse
import httpx

from archive_org.config import OmniConfig


def find_llama_server_executable(explicit_bin: Optional[str] = None) -> Optional[str]:
    """
    Locate standalone llama-server executable on explicit config path,
    system PATH, or common standalone installation paths (e.g. C:\\tools\\llama.cpp).
    """
    if explicit_bin:
        p = Path(explicit_bin).resolve()
        if p.is_file():
            found_str = str(p)
            parent_dir = str(p.parent)
            if parent_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = parent_dir + os.pathsep + os.environ.get("PATH", "")
            return found_str

    found = shutil.which("llama-server")
    if found:
        return found

    user_home = Path.home()
    user_prof = Path(os.environ.get("USERPROFILE", str(user_home)))

    candidates = [
        Path(r"C:\tools\llama.cpp\llama-server.exe"),
        Path(r"C:\llama.cpp\llama-server.exe"),
        Path(r"C:\llama-cpp\llama-server.exe"),
        Path(r"C:\Program Files\llama.cpp\llama-server.exe"),
        user_prof / r"AppData\Local\Programs\llama.cpp\llama-server.exe",
        user_prof / r"AppData\Local\llama.cpp\llama-server.exe",
        user_home / r".local\bin\llama-server.exe",
    ]

    for c in candidates:
        if c.is_file():
            found_str = str(c)
            parent_dir = str(c.parent)
            if parent_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = parent_dir + os.pathsep + os.environ.get("PATH", "")
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(parent_dir)
                except Exception:
                    pass
            return found_str

    return None


def build_llama_server_env(exe_path: str) -> Dict[str, str]:
    """Build a process environment where the llama-server directory is prepended to PATH."""
    env = os.environ.copy()
    parent_dir = str(Path(exe_path).resolve().parent)
    current_path = env.get("PATH", "")
    if parent_dir not in current_path:
        env["PATH"] = parent_dir + os.pathsep + current_path
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(parent_dir)
        except Exception:
            pass
    return env


def probe_gpu_devices(exe_path: str, env: Optional[Dict[str, str]] = None) -> List[str]:
    """
    Run `llama-server.exe --list-devices` to verify whether CUDA GPU devices are available.
    Returns list of discovered GPU devices (e.g. ['CUDA0: NVIDIA GeForce GTX 1060 6GB']).
    """
    if env is None:
        env = build_llama_server_env(exe_path)

    devices: List[str] = []
    try:
        res = subprocess.run(
            [exe_path, "--list-devices"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=env,
        )
        output = (res.stdout or "") + "\n" + (res.stderr or "")
        lines = output.splitlines()
        capturing = False
        for line in lines:
            stripped = line.strip()
            if "Available devices:" in stripped:
                capturing = True
                continue
            if capturing:
                if not stripped:
                    continue
                if stripped.lower() == "(none)":
                    break
                if any(k in stripped.lower() for k in ("cuda", "gpu", "vulkan", "directml", "rocm")):
                    devices.append(stripped)
    except Exception:
        pass
    return devices


def discover_model_files(
    model_dir: str | Path,
    explicit_model: Optional[str] = None,
    explicit_mmproj: Optional[str] = None,
) -> Tuple[Path, Path]:
    """
    Locate the main LFM3-Omni GGUF model and mmproj projector file.
    Returns (model_path, mmproj_path).
    Raises FileNotFoundError if either cannot be resolved.
    """
    directory = Path(model_dir).resolve()
    if not directory.exists() or not directory.is_dir():
        raise FileNotFoundError(f"Model directory does not exist: {directory}")

    model_path: Optional[Path] = None
    mmproj_path: Optional[Path] = None

    if explicit_model:
        p = Path(explicit_model)
        if not p.is_absolute():
            p = directory / p
        if p.is_file():
            model_path = p

    if explicit_mmproj:
        p = Path(explicit_mmproj)
        if not p.is_absolute():
            p = directory / p
        if p.is_file():
            mmproj_path = p

    # Auto-discovery if either is not explicitly found
    all_ggufs = list(directory.glob("*.gguf"))
    if not all_ggufs:
        all_ggufs = list(directory.rglob("*.gguf"))

    for g in all_ggufs:
        name_lower = g.name.lower()
        if "mmproj" in name_lower:
            if mmproj_path is None:
                mmproj_path = g
        else:
            if model_path is None:
                model_path = g

    if model_path is None:
        raise FileNotFoundError(
            f"Could not locate main LFM3-Omni GGUF model file in: {directory}"
        )
    if mmproj_path is None:
        raise FileNotFoundError(
            f"Could not locate mmproj projector GGUF file in: {directory}"
        )

    return model_path, mmproj_path


def parse_host_and_port(server_url: str, default_host: str = "127.0.0.1", default_port: int = 8080) -> Tuple[str, int]:
    """Extract host and port from server_url."""
    try:
        parsed = urlparse(server_url)
        host = parsed.hostname or default_host
        port = parsed.port or default_port
        return host, port
    except Exception:
        return default_host, default_port


def build_llama_server_cmd(config: OmniConfig) -> str:
    """Generate the exact copy-pasteable PowerShell llama-server command tuned for GTX 1060 6GB."""
    model_path, mmproj_path = discover_model_files(
        config.model_dir, config.model_file, config.mmproj_file
    )
    host, port = parse_host_and_port(config.server_url)
    exe = find_llama_server_executable(config.server_bin) or "llama-server"

    cmd = (
        f'"{exe}" -m "{model_path}" '
        f'--mmproj "{mmproj_path}" '
        f"--reasoning off --jinja -ngl {config.gpu_layers} -c {config.context_size} "
        f"--host {host} --port {port}"
    )
    return cmd


def check_server_health(server_url: str, timeout_sec: float = 5.0) -> Tuple[bool, str]:
    """
    Check if llama-server is running and responsive via /health or /v1/models.
    Returns (reachable, details).
    """
    base_url = server_url.rstrip("/")
    if base_url.endswith("/v1"):
        root_url = base_url[:-3]
    else:
        root_url = base_url

    health_url = f"{root_url}/health"
    models_url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"

    connect_timeout = min(timeout_sec, 0.4)
    with httpx.Client(timeout=httpx.Timeout(timeout_sec, connect=connect_timeout)) as client:
        # Try /health first
        try:
            resp = client.get(health_url)
            if resp.status_code == 200:
                return True, "Server healthy (200 OK via /health)"
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            return False, f"Server unreachable at {server_url}: {e}"
        except Exception:
            pass

        # Try /v1/models fallback only if port accepted a connection
        try:
            resp = client.get(models_url)
            if resp.status_code == 200:
                data = resp.json()
                model_id = "unknown"
                if "data" in data and len(data["data"]) > 0:
                    model_id = data["data"][0].get("id", "unknown")
                return True, f"Server operational (model: {model_id})"
        except Exception as e:
            return False, f"Server unreachable at {server_url}: {e}"

    return False, f"Server returned non-200 at {server_url}"
