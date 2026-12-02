"""ffprobe video and audio stream inspector for multimedia assets."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional


@dataclass
class VideoAudioProbe:
    duration_sec: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    video_codec: Optional[str] = None
    has_audio: bool = False
    audio_codec: Optional[str] = None
    audio_sample_rate: Optional[int] = None
    audio_channels: Optional[int] = None
    is_high_fps: bool = False


def parse_fps(rate_str: Optional[str]) -> Optional[float]:
    """Safely parse rational frame rates like '60000/1001' or '30/1'."""
    if not rate_str or rate_str == "0/0":
        return None
    try:
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            denominator = float(den)
            if denominator == 0:
                return None
            return round(float(num) / denominator, 3)
        val = float(rate_str)
        return round(val, 3) if val > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def find_ffprobe_executable() -> Optional[str]:
    """Locate ffprobe executable on PATH or common Windows install paths."""
    found = shutil.which("ffprobe")
    if found:
        return found

    candidates = [
        Path(os.path.expanduser(r"~\AppData\Local\Programs\ffmpeg\bin\ffprobe.exe")),
        Path(os.path.expanduser(r"~\scoop\shims\ffprobe.exe")),
        Path(r"C:\ffmpeg\bin\ffprobe.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffprobe.exe"),
        Path(r"C:\tools\ffmpeg\bin\ffprobe.exe"),
    ]
    for c in candidates:
        if c.is_file():
            found_str = str(c)
            parent_dir = str(c.parent)
            if parent_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = parent_dir + os.pathsep + os.environ.get("PATH", "")
            return found_str
    return None


def probe_video_audio(file_path: str | Path) -> VideoAudioProbe:
    """
    Run ffprobe to extract video dimensions, codecs, duration, framerate,
    and audio presence/codec details.
    """
    path = Path(file_path)
    ffprobe_cmd = find_ffprobe_executable() or "ffprobe"

    cmd = [
        ffprobe_cmd,
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=True,
        )
        data: Dict[str, Any] = json.loads(proc.stdout)
    except Exception as e:
        # Return empty probe on probe failure
        return VideoAudioProbe()

    format_info = data.get("format", {})
    streams = data.get("streams", [])

    duration: Optional[float] = None
    if "duration" in format_info:
        try:
            duration = float(format_info["duration"])
        except ValueError:
            pass

    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    video_codec: Optional[str] = None

    has_audio = False
    audio_codec: Optional[str] = None
    audio_sample_rate: Optional[int] = None
    audio_channels: Optional[int] = None

    for s in streams:
        codec_type = s.get("codec_type")
        if codec_type == "video" and video_codec is None:
            # First video stream found
            video_codec = s.get("codec_name")
            width = s.get("width")
            height = s.get("height")
            
            # FPS: prefer avg_frame_rate, fallback to r_frame_rate
            parsed_fps = parse_fps(s.get("avg_frame_rate"))
            if parsed_fps is None or parsed_fps <= 0:
                parsed_fps = parse_fps(s.get("r_frame_rate"))
            fps = parsed_fps

            if duration is None and "duration" in s:
                try:
                    duration = float(s["duration"])
                except ValueError:
                    pass

        elif codec_type == "audio" and not has_audio:
            # First audio stream found
            has_audio = True
            audio_codec = s.get("codec_name")
            try:
                if "sample_rate" in s:
                    audio_sample_rate = int(s["sample_rate"])
                if "channels" in s:
                    audio_channels = int(s["channels"])
            except ValueError:
                pass

    is_high_fps = bool(fps and fps >= 50.0)

    return VideoAudioProbe(
        duration_sec=duration,
        width=width,
        height=height,
        fps=fps,
        video_codec=video_codec,
        has_audio=has_audio,
        audio_codec=audio_codec,
        audio_sample_rate=audio_sample_rate,
        audio_channels=audio_channels,
        is_high_fps=is_high_fps,
    )
