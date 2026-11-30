"""Pytest configuration and synthetic test media fixtures."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Generator

import pytest
from PIL import Image, ImageDraw, ImageFilter


def generate_synthetic_image(
    path: Path,
    text: str = "Test Image",
    blur_radius: float = 0.0,
    timestamp: datetime | None = None,
) -> None:
    """Generate a synthetic test image with crisp edges and optional Gaussian blur."""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)

    # Draw high-contrast shapes and patterns
    for i in range(10, 630, 20):
        draw.line([(i, 10), (i, 470)], fill=(20, 20, 80), width=3)
    for j in range(10, 470, 20):
        draw.line([(10, j), (630, j)], fill=(80, 20, 20), width=2)

    draw.rectangle([150, 150, 490, 330], fill=(255, 255, 0), outline=(0, 0, 0), width=5)
    draw.text((200, 220), text, fill=(0, 0, 0))

    if blur_radius > 0:
        img = img.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    exif = img.getexif()
    if timestamp:
        # Standard Exif DateTimeOriginal format: YYYY:MM:DD HH:MM:SS
        exif_ts = timestamp.strftime("%Y:%m:%d %H:%M:%S")
        # 306 = DateTime, 36867 = DateTimeOriginal, 36868 = DateTimeDigitized
        exif[306] = exif_ts
        exif[36867] = exif_ts
        exif[36868] = exif_ts

    img.save(path, format="JPEG", quality=95, exif=exif)

    if timestamp:
        ts_epoch = timestamp.timestamp()
        os.utime(path, (ts_epoch, ts_epoch))


def generate_synthetic_mp4(
    path: Path,
    with_audio: bool = True,
    duration_sec: int = 1,
) -> None:
    """Generate a short test MP4 with or without audio using ffmpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = shutil.which("ffmpeg") or "ffmpeg"

    if with_audio:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-f", "lavfi",
            "-i", f"testsrc=duration={duration_sec}:size=320x240:rate=30",
            "-f", "lavfi",
            "-i", f"sine=frequency=1000:duration={duration_sec}",
            "-c:v", "libx264",
            "-c:a", "aac",
            "-pix_fmt", "yuv420p",
            str(path),
        ]
    else:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v", "error",
            "-f", "lavfi",
            "-i", f"testsrc=duration={duration_sec}:size=320x240:rate=30",
            "-c:v", "libx264",
            "-an",
            "-pix_fmt", "yuv420p",
            str(path),
        ]

    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=15)
    except Exception:
        # Fallback empty dummy file if ffmpeg is somehow absent
        path.write_bytes(b"\x00" * 1024)


@pytest.fixture
def synthetic_drive(tmp_path: Path) -> Generator[Path, None, None]:
    """
    Creates a full synthetic test drive structure:
    1. A mock burst of 4 similar images (burst_01..04) where burst_02 is sharp and 1,3,4 are blurred.
    2. RAW+JPG+XMP stem group (DSC_0100.jpg, DSC_0100.dng, DSC_0100.xmp).
    3. Exact duplicate file in two folders (wildlife/lion_01.jpg and backup/lion_copy.jpg).
    4. Two short FFmpeg-generated MP4s (one with sine audio, one silent).
    """
    drive_root = tmp_path / "synthetic_drive_01"
    drive_root.mkdir(parents=True, exist_ok=True)

    base_time = datetime(2025, 3, 15, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Burst folder: 4 similar images with < 2.0s delta, burst_02 sharpest
    burst_dir = drive_root / "2025_03_Kenya" / "cheetah_burst"
    burst_dir.mkdir(parents=True, exist_ok=True)

    # Frame 1: blurred (radius 3) at t0
    generate_synthetic_image(burst_dir / "burst_01.jpg", "Cheetah Running", blur_radius=3.0, timestamp=base_time)
    # Frame 2: SHARPEST (radius 0) at t0 + 0.4s
    generate_synthetic_image(burst_dir / "burst_02.jpg", "Cheetah Running", blur_radius=0.0, timestamp=base_time + timedelta(seconds=0.4))
    # Frame 3: blurred (radius 2) at t0 + 0.8s
    generate_synthetic_image(burst_dir / "burst_03.jpg", "Cheetah Running", blur_radius=2.0, timestamp=base_time + timedelta(seconds=0.8))
    # Frame 4: heavily blurred (radius 5) at t0 + 1.2s
    generate_synthetic_image(burst_dir / "burst_04.jpg", "Cheetah Running", blur_radius=5.0, timestamp=base_time + timedelta(seconds=1.2))

    # 2. RAW+JPG+XMP stem group
    group_dir = drive_root / "2025_03_Kenya" / "lions"
    group_dir.mkdir(parents=True, exist_ok=True)
    lion_time = base_time + timedelta(hours=2)

    # JPG
    generate_synthetic_image(group_dir / "DSC_0100.jpg", "Lion Resting", blur_radius=0.5, timestamp=lion_time)
    # Mock RAW/DNG (simulated by saving TIFF as DNG format)
    raw_img = Image.new("RGB", (640, 480), color=(100, 150, 200))
    raw_path = group_dir / "DSC_0100.dng"
    raw_img.save(raw_path, format="TIFF")
    os.utime(raw_path, (lion_time.timestamp(), lion_time.timestamp()))

    # Sidecar XMP
    xmp_path = group_dir / "DSC_0100.xmp"
    xmp_content = """<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmp:Rating="5">
   <dc:subject>
    <rdf:Bag>
     <rdf:li>Lion</rdf:li>
     <rdf:li>Kenya</rdf:li>
    </rdf:Bag>
   </dc:subject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""
    xmp_path.write_text(xmp_content, encoding="utf-8")

    # 3. Exact duplicate across folders
    lion_orig = drive_root / "2025_03_Kenya" / "wildlife" / "lion_01.jpg"
    generate_synthetic_image(lion_orig, "Lion Portrait", blur_radius=0.0, timestamp=lion_time + timedelta(minutes=10))

    lion_copy_dir = drive_root / "backup_archive"
    lion_copy_dir.mkdir(parents=True, exist_ok=True)
    lion_copy = lion_copy_dir / "lion_copy.jpg"
    shutil.copy2(lion_orig, lion_copy)

    # 4. Videos: with audio and silent
    video_dir = drive_root / "2025_03_Kenya" / "video"
    video_dir.mkdir(parents=True, exist_ok=True)
    generate_synthetic_mp4(video_dir / "clip_with_audio.mp4", with_audio=True)
    generate_synthetic_mp4(video_dir / "clip_silent.mp4", with_audio=False)

    yield drive_root
