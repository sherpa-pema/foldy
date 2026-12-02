"""Read-only media preprocessor: RAW preview extraction, 768px resize, video keyframes, 16kHz WAV, silence check."""

from __future__ import annotations

import base64
import io
import logging
import math
import os
import shutil
import subprocess
import tempfile
import wave
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generator, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

from archive_org.config import OmniConfig
from archive_org.ingest.exif import ExifBatchProcessor


@dataclass
class PreparedFrame:
    timestamp_sec: float
    image_bytes: bytes
    b64_data: str


@dataclass
class PreparedMediaChunk:
    frames: List[PreparedFrame] = field(default_factory=list)
    audio_b64: Optional[str] = None
    audio_dbfs: Optional[float] = None
    has_audio: bool = False
    is_audio_silent: bool = True
    start_sec: float = 0.0
    end_sec: float = 0.0
    duration_sec: float = 0.0
    frame_timestamps: List[float] = field(default_factory=list)


def compute_audio_rms_dbfs(wav_bytes: bytes) -> float:
    """
    Compute RMS dBFS from 16-bit mono PCM WAV bytes.
    Full scale sine is ~0 dBFS; silence is <= -60 dBFS.
    """
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            n_frames = wf.getnframes()
            if n_frames == 0 or sampwidth != 2:
                return -100.0
            raw_data = wf.readframes(n_frames)

        samples = np.frombuffer(raw_data, dtype=np.int16)
        if len(samples) == 0:
            return -100.0

        rms = np.sqrt(np.mean(samples.astype(np.float64) ** 2))
        if rms <= 0:
            return -100.0

        dbfs = 20.0 * np.log10(rms / 32768.0)
        return float(dbfs)
    except Exception:
        return -100.0


def normalize_image_to_jpeg_b64(
    img: Image.Image,
    max_edge: int = 768,
    quality: int = 85,
) -> Tuple[bytes, str]:
    """Auto-orient, scale so longest edge <= max_edge, and return (jpeg_bytes, b64_str)."""
    # EXIF auto-orientation
    img = ImageOps.exif_transpose(img)
    if img.mode != "RGB":
        img = img.convert("RGB")

    width, height = img.size
    longest = max(width, height)
    if longest > max_edge:
        scale = max_edge / float(longest)
        new_w = max(1, int(round(width * scale)))
        new_h = max(1, int(round(height * scale)))
        img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    jpeg_bytes = buf.getvalue()
    b64_str = base64.b64encode(jpeg_bytes).decode("ascii")
    return jpeg_bytes, b64_str


logger = logging.getLogger(__name__)


def find_ffmpeg_executable() -> Optional[str]:
    """Locate ffmpeg executable on PATH or common Windows install paths."""
    found = shutil.which("ffmpeg")
    if found:
        return found

    candidates = [
        Path(os.path.expanduser(r"~\AppData\Local\Programs\ffmpeg\bin\ffmpeg.exe")),
        Path(os.path.expanduser(r"~\scoop\shims\ffmpeg.exe")),
        Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
        Path(r"C:\tools\ffmpeg\bin\ffmpeg.exe"),
    ]
    for c in candidates:
        if c.is_file():
            found_str = str(c)
            parent_dir = str(c.parent)
            if parent_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = parent_dir + os.pathsep + os.environ.get("PATH", "")
            return found_str
    return None


class MediaPreprocessor:
    """Read-only media extractor preparing normalized vision frames and audio waveforms for LFM3 Omni."""

    def __init__(self, config: OmniConfig, tmp_root: Optional[str | Path] = None) -> None:
        self.config = config
        self.tmp_root = Path(tmp_root or "data/tmp_media")
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.ffmpeg_cmd = find_ffmpeg_executable() or "ffmpeg"

    @contextmanager
    def create_temp_dir(self) -> Generator[Path, None, None]:
        """Scoped temporary directory inside data/tmp_media guaranteed to be cleaned up."""
        tmp = Path(tempfile.mkdtemp(prefix="omni_prep_", dir=str(self.tmp_root)))
        try:
            yield tmp
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def prepare_photo(
        self,
        file_path: Path,
        media_type: str,
        exif_processor: Optional[ExifBatchProcessor] = None,
    ) -> PreparedMediaChunk:
        """
        Prepares a single photo or RAW photo for vision analysis.
        RAW files extract embedded JPEG preview in memory without demosaicing.
        """
        if media_type == "raw_photo":
            preview_bytes = None
            if exif_processor:
                preview_bytes = exif_processor.extract_embedded_preview(file_path)
            else:
                with ExifBatchProcessor() as proc:
                    preview_bytes = proc.extract_embedded_preview(file_path)

            if preview_bytes:
                img = Image.open(io.BytesIO(preview_bytes))
            else:
                # Fallback to direct Pillow open if possible
                img = Image.open(file_path)
        else:
            img = Image.open(file_path)

        jpeg_bytes, b64_str = normalize_image_to_jpeg_b64(
            img,
            max_edge=self.config.max_image_edge_px,
            quality=self.config.jpeg_quality,
        )

        frame = PreparedFrame(
            timestamp_sec=0.0,
            image_bytes=jpeg_bytes,
            b64_data=b64_str,
        )

        return PreparedMediaChunk(
            frames=[frame],
            has_audio=False,
            is_audio_silent=True,
            start_sec=0.0,
            end_sec=0.0,
            duration_sec=0.0,
            frame_timestamps=[0.0],
        )

    def prepare_video_chunks(
        self,
        file_path: Path,
        duration_sec: float,
        has_audio: bool,
    ) -> List[PreparedMediaChunk]:
        """
        Extract keyframes and audio chunks from a video file without altering the source.
        For videos <= 90s, yields 1 chunk.
        For videos > 90s, splits into logical analysis windows (up to video_chunk_max_sec).
        """
        chunks: List[PreparedMediaChunk] = []
        chunk_window = float(self.config.video_chunk_max_sec)

        if duration_sec <= 90.0:
            windows = [(0.0, max(0.5, duration_sec))]
        else:
            # Segment into windows, capped at 10 windows max to avoid stalling overnight batches
            windows = []
            cur_start = 0.0
            max_windows = 10
            while cur_start < duration_sec and len(windows) < max_windows:
                cur_end = min(duration_sec, cur_start + chunk_window)
                windows.append((cur_start, cur_end))
                cur_start = cur_end

        with self.create_temp_dir() as tmp_dir:
            for w_start, w_end in windows:
                w_dur = w_end - w_start
                # Determine number of frames to sample
                if duration_sec <= 15.0:
                    target_frames = self.config.video_max_frames_short
                else:
                    target_frames = self.config.video_max_frames_long

                # Compute frame timestamps
                if target_frames == 1:
                    ts_list = [w_start + (w_dur / 2.0)]
                else:
                    step = w_dur / (target_frames + 1)
                    ts_list = [round(w_start + step * (i + 1), 2) for i in range(target_frames)]

                # Extract frames via ffmpeg
                video_edge = int(getattr(self.config, "video_max_image_edge_px", 512))
                scale_filter = (
                    f"scale=w='min({video_edge},iw)':h='min({video_edge},ih)':"
                    "force_original_aspect_ratio=decrease"
                )
                extracted_frames: List[PreparedFrame] = []
                for ts in ts_list:
                    out_jpg = tmp_dir / f"f_{ts:.2f}.jpg"
                    cmd = [
                        self.ffmpeg_cmd,
                        "-y",
                        "-v", "error",
                        "-ss", f"{ts:.3f}",
                        "-i", str(file_path),
                        "-frames:v", "1",
                        "-vf", scale_filter,
                        "-q:v", "3",
                        str(out_jpg),
                    ]
                    try:
                        subprocess.run(cmd, check=True, capture_output=True, timeout=20)
                        if out_jpg.exists():
                            with Image.open(out_jpg) as img:
                                jpeg_bytes, b64_str = normalize_image_to_jpeg_b64(
                                    img,
                                    max_edge=video_edge,
                                    quality=self.config.jpeg_quality,
                                )
                                extracted_frames.append(
                                    PreparedFrame(
                                        timestamp_sec=ts,
                                        image_bytes=jpeg_bytes,
                                        b64_data=b64_str,
                                    )
                                )
                    except subprocess.CalledProcessError as e:
                        stderr_text = (
                            e.stderr.decode("utf-8", errors="replace").strip()
                            if isinstance(e.stderr, bytes)
                            else str(e.stderr or "")
                        )
                        logger.warning(
                            "ffmpeg frame extract failed for %s at %.2fs: %s",
                            file_path.name,
                            ts,
                            stderr_text or e,
                        )
                        continue
                    except Exception as e:
                        logger.warning(
                            "ffmpeg frame extract error for %s at %.2fs: %s",
                            file_path.name,
                            ts,
                            e,
                        )
                        continue

                # Fallback: if timestamped seeks yielded 0 frames, try first decodable frame at -ss 0
                if not extracted_frames:
                    fallback_jpg = tmp_dir / "f_fallback_0.jpg"
                    cmd_fallback = [
                        self.ffmpeg_cmd,
                        "-y",
                        "-v", "error",
                        "-ss", "0",
                        "-i", str(file_path),
                        "-frames:v", "1",
                        "-vf", scale_filter,
                        "-q:v", "3",
                        str(fallback_jpg),
                    ]
                    try:
                        subprocess.run(cmd_fallback, check=True, capture_output=True, timeout=20)
                        if fallback_jpg.exists():
                            with Image.open(fallback_jpg) as img:
                                jpeg_bytes, b64_str = normalize_image_to_jpeg_b64(
                                    img,
                                    max_edge=video_edge,
                                    quality=self.config.jpeg_quality,
                                )
                                extracted_frames.append(
                                    PreparedFrame(
                                        timestamp_sec=0.0,
                                        image_bytes=jpeg_bytes,
                                        b64_data=b64_str,
                                    )
                                )
                    except subprocess.CalledProcessError as e:
                        stderr_text = (
                            e.stderr.decode("utf-8", errors="replace").strip()
                            if isinstance(e.stderr, bytes)
                            else str(e.stderr or "")
                        )
                        logger.warning(
                            "ffmpeg fallback frame-0 extract failed for %s: %s",
                            file_path.name,
                            stderr_text or e,
                        )
                    except Exception as e:
                        logger.warning(
                            "ffmpeg fallback frame-0 extract error for %s: %s",
                            file_path.name,
                            e,
                        )

                # Extract audio slice if has_audio
                audio_b64: Optional[str] = None
                audio_dbfs: Optional[float] = None
                is_silent = True

                if has_audio:
                    audio_dur = min(w_dur, float(self.config.audio_max_sec))
                    out_wav = tmp_dir / f"a_{w_start:.1f}.wav"
                    cmd_audio = [
                        self.ffmpeg_cmd,
                        "-y",
                        "-v", "error",
                        "-ss", f"{w_start:.3f}",
                        "-t", f"{audio_dur:.3f}",
                        "-i", str(file_path),
                        "-vn",
                        "-ac", "1",
                        "-ar", str(self.config.audio_sample_rate),
                        "-c:a", "pcm_s16le",
                        "-f", "wav",
                        str(out_wav),
                    ]
                    try:
                        subprocess.run(cmd_audio, check=True, capture_output=True, timeout=20)
                        if out_wav.exists():
                            wav_bytes = out_wav.read_bytes()
                            audio_dbfs = compute_audio_rms_dbfs(wav_bytes)
                            if audio_dbfs >= self.config.audio_silence_dbfs_threshold:
                                is_silent = False
                                audio_b64 = base64.b64encode(wav_bytes).decode("ascii")
                    except Exception:
                        pass

                actual_timestamps = [f.timestamp_sec for f in extracted_frames]
                chunks.append(
                    PreparedMediaChunk(
                        frames=extracted_frames,
                        audio_b64=audio_b64,
                        audio_dbfs=audio_dbfs,
                        has_audio=has_audio,
                        is_audio_silent=is_silent,
                        start_sec=w_start,
                        end_sec=w_end,
                        duration_sec=w_dur,
                        frame_timestamps=actual_timestamps,
                    )
                )

        return chunks
