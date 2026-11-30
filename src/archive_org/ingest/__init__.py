"""Ingest module for file walking, hashing, EXIF, probing, burst detection, and pipeline orchestration."""

from .pipeline import IngestAgent, IngestStats
from .walker import walk_media_files, DiscoveredFile
from .drive import register_or_get_drive, get_volume_serial_number
from .hasher import compute_blake3_hash
from .probe import probe_video_audio, VideoAudioProbe
from .burst import cluster_and_score_bursts
from .exif import ExifBatchProcessor, ParsedExif, compute_preview_metrics

__all__ = [
    "IngestAgent",
    "IngestStats",
    "walk_media_files",
    "DiscoveredFile",
    "register_or_get_drive",
    "get_volume_serial_number",
    "compute_blake3_hash",
    "probe_video_audio",
    "VideoAudioProbe",
    "cluster_and_score_bursts",
    "ExifBatchProcessor",
    "ParsedExif",
    "compute_preview_metrics",
]
