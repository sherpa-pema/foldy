"""Configuration loader and schema models."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
import yaml


def _default_model_dir() -> str:
    """Resolve default model directory under current user profile."""
    return str(Path.home() / ".lmstudio" / "models" / "LiquidAI" / "LFM3-Omni-2B-GGUF")


@dataclass
class DatabaseConfig:
    path: str = "data/chungba_archive.db"
    cache_dir: str = "data/cache"
    tmp_media_dir: str = "data/tmp_media"
    batch_commit_size: int = 100


@dataclass
class MediaExtensionsConfig:
    raw_photo: List[str] = field(
        default_factory=lambda: [
            ".cr2", ".cr3", ".nef", ".arw", ".dng", ".raf", ".orf", ".rw2"
        ]
    )
    photo: List[str] = field(
        default_factory=lambda: [
            ".jpg", ".jpeg", ".tif", ".tiff", ".heic", ".png"
        ]
    )
    video: List[str] = field(
        default_factory=lambda: [
            ".mp4", ".mov", ".mxf", ".mts", ".m2ts", ".avi", ".mkv"
        ]
    )
    sidecar: List[str] = field(
        default_factory=lambda: [
            ".xmp", ".thm", ".lrv", ".srt"
        ]
    )

    def get_media_type(self, ext: str) -> Optional[str]:
        """Return the normalized media_type string or None if unsupported."""
        e = ext.lower()
        if not e.startswith("."):
            e = f".{e}"
        if e in self.raw_photo:
            return "raw_photo"
        if e in self.photo:
            return "photo"
        if e in self.video:
            return "video"
        if e in self.sidecar:
            return "sidecar"
        return None

    def all_supported_extensions(self) -> Set[str]:
        """Set of all recognized extensions in lowercase."""
        return set(
            [ext.lower() for ext in self.raw_photo + self.photo + self.video + self.sidecar]
        )


@dataclass
class BurstConfig:
    time_window_sec: float = 2.0
    phash_max_distance: int = 10
    long_burst_threshold: int = 10
    long_burst_hero_count: int = 2
    normal_burst_hero_count: int = 1


@dataclass
class OmniConfig:
    model_dir: str = field(default_factory=_default_model_dir)
    model_file: str = ""
    mmproj_file: str = ""
    server_bin: str = r"C:\tools\llama.cpp\llama-server.exe"
    gpu_layers: int = 99
    context_size: int = 8192
    server_url: str = "http://127.0.0.1:4212/v1"
    timeout_sec: int = 180
    max_image_edge_px: int = 768
    video_max_image_edge_px: int = 512
    jpeg_quality: int = 85
    video_max_frames_short: int = 3
    video_max_frames_long: int = 4
    video_chunk_max_sec: int = 60
    audio_sample_rate: int = 16000
    audio_max_sec: int = 15
    audio_silence_dbfs_threshold: float = -45.0
    max_retries: int = 2
    batch_commit_size: int = 1
    enabled: bool = True
    species_glossary: List[str] = field(
        default_factory=lambda: [
            "Snow Leopard",
            "Red Panda",
            "Himalayan Monal",
            "Bengal Tiger",
            "One-horned Rhinoceros",
            "Sarus Crane",
            "Himalayan Griffon",
            "Satyr Tragopan",
            "Gharial",
            "Asian Elephant",
        ]
    )
    location_hints: List[str] = field(
        default_factory=lambda: [
            "Bardiya National Park",
            "Chitwan National Park",
            "Sagarmatha National Park",
            "Annapurna Conservation Area",
            "Langtang National Park",
            "Koshi Tappu",
        ]
    )


@dataclass
class AppConfig:
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    media_extensions: MediaExtensionsConfig = field(default_factory=MediaExtensionsConfig)
    skip_directories: List[str] = field(
        default_factory=lambda: [
            "$RECYCLE.BIN",
            "System Volume Information",
            ".Spotlight-V100",
            ".Trashes",
            "__MACOSX",
            ".git",
        ]
    )
    burst: BurstConfig = field(default_factory=BurstConfig)
    omni: OmniConfig = field(default_factory=OmniConfig)


def load_config(config_path: Optional[str | Path] = None) -> AppConfig:
    """Load configuration from YAML file or return defaults."""
    if config_path is None:
        default_candidates = [
            Path("config.yaml"),
            Path(__file__).resolve().parent.parent.parent / "config.yaml",
        ]
        for candidate in default_candidates:
            if candidate.is_file():
                config_path = candidate
                break

    if config_path is None or not Path(config_path).is_file():
        return AppConfig()

    with open(config_path, "r", encoding="utf-8") as f:
        data: Dict[str, Any] = yaml.safe_load(f) or {}

    db_data = data.get("database", {})
    db_config = DatabaseConfig(
        path=db_data.get("path", "data/chungba_archive.db"),
        cache_dir=db_data.get("cache_dir", "data/cache"),
        tmp_media_dir=db_data.get("tmp_media_dir", "data/tmp_media"),
        batch_commit_size=int(db_data.get("batch_commit_size", 100)),
    )

    ext_data = data.get("media_extensions", {})
    media_ext_config = MediaExtensionsConfig(
        raw_photo=ext_data.get("raw_photo", MediaExtensionsConfig().raw_photo),
        photo=ext_data.get("photo", MediaExtensionsConfig().photo),
        video=ext_data.get("video", MediaExtensionsConfig().video),
        sidecar=ext_data.get("sidecar", MediaExtensionsConfig().sidecar),
    )

    skip_dirs = data.get("skip_directories", AppConfig().skip_directories)

    burst_data = data.get("burst", {})
    burst_config = BurstConfig(
        time_window_sec=float(burst_data.get("time_window_sec", 2.0)),
        phash_max_distance=int(burst_data.get("phash_max_distance", 10)),
        long_burst_threshold=int(burst_data.get("long_burst_threshold", 10)),
        long_burst_hero_count=int(burst_data.get("long_burst_hero_count", 2)),
        normal_burst_hero_count=int(burst_data.get("normal_burst_hero_count", 1)),
    )

    def _expand_path(val: Any) -> str:
        if not val or not isinstance(val, str):
            return ""
        return os.path.expandvars(os.path.expanduser(val.strip()))

    # Allow either 'omni' or 'vision' section in config
    omni_data = data.get("omni", data.get("vision", {}))
    omni_config = OmniConfig(
        model_dir=_expand_path(omni_data.get("model_dir", OmniConfig().model_dir)),
        model_file=_expand_path(omni_data.get("model_file", OmniConfig().model_file)),
        mmproj_file=_expand_path(omni_data.get("mmproj_file", OmniConfig().mmproj_file)),
        server_bin=_expand_path(omni_data.get("server_bin", OmniConfig().server_bin)),
        gpu_layers=int(omni_data.get("gpu_layers", OmniConfig().gpu_layers)),
        context_size=int(omni_data.get("context_size", OmniConfig().context_size)),
        server_url=omni_data.get("server_url", OmniConfig().server_url),
        timeout_sec=int(omni_data.get("timeout_sec", OmniConfig().timeout_sec)),
        max_image_edge_px=int(omni_data.get("max_image_edge_px", OmniConfig().max_image_edge_px)),
        jpeg_quality=int(omni_data.get("jpeg_quality", OmniConfig().jpeg_quality)),
        video_max_frames_short=int(omni_data.get("video_max_frames_short", OmniConfig().video_max_frames_short)),
        video_max_frames_long=int(omni_data.get("video_max_frames_long", OmniConfig().video_max_frames_long)),
        video_chunk_max_sec=int(omni_data.get("video_chunk_max_sec", OmniConfig().video_chunk_max_sec)),
        audio_sample_rate=int(omni_data.get("audio_sample_rate", OmniConfig().audio_sample_rate)),
        audio_max_sec=int(omni_data.get("audio_max_sec", OmniConfig().audio_max_sec)),
        audio_silence_dbfs_threshold=float(omni_data.get("audio_silence_dbfs_threshold", OmniConfig().audio_silence_dbfs_threshold)),
        max_retries=int(omni_data.get("max_retries", OmniConfig().max_retries)),
        batch_commit_size=int(omni_data.get("batch_commit_size", OmniConfig().batch_commit_size)),
        enabled=bool(omni_data.get("enabled", OmniConfig().enabled)),
    )

    return AppConfig(
        database=db_config,
        media_extensions=media_ext_config,
        skip_directories=skip_dirs,
        burst=burst_config,
        omni=omni_config,
    )
