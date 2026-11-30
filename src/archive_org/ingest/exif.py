"""Batched ExifTool metadata parsing, embedded preview extraction, and sharpness scoring."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import cv2
import exiftool
import imagehash
import numpy as np
from PIL import Image


@dataclass
class ParsedExif:
    captured_at_utc: Optional[str] = None
    camera_make: Optional[str] = None
    camera_model: Optional[str] = None
    lens_model: Optional[str] = None
    focal_length_mm: Optional[float] = None
    iso: Optional[int] = None
    shutter_speed: Optional[str] = None
    aperture: Optional[float] = None
    gps_lat: Optional[float] = None
    gps_lon: Optional[float] = None
    existing_rating: int = 0
    existing_keywords_json: Optional[str] = None
    image_width: Optional[int] = None
    image_height: Optional[int] = None


def find_exiftool_executable() -> Optional[str]:
    """Locate exiftool executable on PATH or common Windows install paths."""
    found = shutil.which("exiftool")
    if found:
        return found

    candidates = [
        Path(os.path.expanduser(r"~\AppData\Local\Programs\ExifTool\exiftool.exe")),
        Path(r"C:\Program Files\ExifTool\exiftool.exe"),
        Path(r"C:\Program Files (x86)\ExifTool\exiftool.exe"),
        Path(r"C:\exiftool\exiftool.exe"),
    ]
    for c in candidates:
        if c.is_file():
            found_str = str(c)
            # Add to PATH so pyexiftool and subprocesses find it seamlessly
            parent_dir = str(c.parent)
            if parent_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = parent_dir + os.pathsep + os.environ.get("PATH", "")
            return found_str
    return None


def parse_exif_timestamp(ts_str: Optional[str]) -> Optional[str]:
    """Parse Exif timestamps like '2024:05:12 14:32:05' or with timezone into ISO format."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    ts_clean = ts_str.strip()
    # Match standard Exif pattern: YYYY:MM:DD HH:MM:SS
    match = re.match(
        r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2}|Z)?$",
        ts_clean,
    )
    if match:
        year, month, day, hour, minute, second, subsecond, tz = match.groups()
        iso_str = f"{year}-{month}-{day}T{hour}:{minute}:{second}"
        if subsecond:
            iso_str += f".{subsecond[:3]}"
        if tz:
            iso_str += tz
        return iso_str
    try:
        dt = datetime.fromisoformat(ts_clean)
        return dt.isoformat()
    except Exception:
        return None


def parse_float_val(val: Any) -> Optional[float]:
    """Parse numeric float from strings like '50.0 mm' or 'f/2.8'."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = re.sub(r"[^\d.-]", "", val)
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def extract_metadata_from_tags(tags: Dict[str, Any]) -> ParsedExif:
    """Normalize raw ExifTool tag dictionary into structured ParsedExif."""
    captured_at = (
        tags.get("EXIF:DateTimeOriginal")
        or tags.get("QuickTime:CreateDate")
        or tags.get("EXIF:CreateDate")
        or tags.get("IPTC:DateCreated")
        or tags.get("File:FileModifyDate")
    )
    captured_iso = parse_exif_timestamp(captured_at)

    make = tags.get("EXIF:Make") or tags.get("QuickTime:Make")
    model = tags.get("EXIF:Model") or tags.get("QuickTime:Model")
    lens = tags.get("EXIF:LensModel") or tags.get("Composite:LensSpec") or tags.get("EXIF:Lens")

    focal_len = parse_float_val(tags.get("EXIF:FocalLength") or tags.get("Composite:FocalLength35efl"))
    
    iso_val: Optional[int] = None
    raw_iso = tags.get("EXIF:ISO")
    if raw_iso is not None:
        try:
            iso_val = int(raw_iso)
        except (ValueError, TypeError):
            pass

    shutter = tags.get("EXIF:ExposureTime") or tags.get("EXIF:ShutterSpeedValue")
    shutter_str = str(shutter) if shutter is not None else None

    aperture = parse_float_val(tags.get("EXIF:FNumber") or tags.get("Composite:Aperture"))

    # GPS coordinates
    gps_lat = parse_float_val(tags.get("Composite:GPSLatitude") or tags.get("EXIF:GPSLatitude"))
    gps_lon = parse_float_val(tags.get("Composite:GPSLongitude") or tags.get("EXIF:GPSLongitude"))
    if gps_lat is not None and str(tags.get("EXIF:GPSLatitudeRef", "")).upper() == "S":
        gps_lat = -abs(gps_lat)
    if gps_lon is not None and str(tags.get("EXIF:GPSLongitudeRef", "")).upper() == "W":
        gps_lon = -abs(gps_lon)

    # Rating (Lightroom / XMP rating 0-5)
    rating_raw = tags.get("XMP:Rating") or tags.get("EXIF:Rating") or 0
    try:
        rating = max(0, min(5, int(rating_raw)))
    except (ValueError, TypeError):
        rating = 0

    # Keywords
    raw_keywords = (
        tags.get("XMP:Subject")
        or tags.get("IPTC:Keywords")
        or tags.get("QuickTime:Keywords")
    )
    keywords_json: Optional[str] = None
    if raw_keywords:
        if isinstance(raw_keywords, list):
            keywords_json = json.dumps([str(k) for k in raw_keywords])
        else:
            keywords_json = json.dumps([str(raw_keywords)])

    # Image dimensions
    w_raw = tags.get("EXIF:ImageWidth") or tags.get("File:ImageWidth") or tags.get("QuickTime:ImageWidth")
    h_raw = tags.get("EXIF:ImageHeight") or tags.get("File:ImageHeight") or tags.get("QuickTime:ImageHeight")
    img_w: Optional[int] = int(w_raw) if isinstance(w_raw, (int, float)) else None
    img_h: Optional[int] = int(h_raw) if isinstance(h_raw, (int, float)) else None
    if (img_w is None or img_h is None) and tags.get("Composite:ImageSize"):
        size_str = str(tags.get("Composite:ImageSize"))
        if "x" in size_str.lower():
            parts = size_str.lower().split("x", 1)
            try:
                img_w = int(parts[0].strip())
                img_h = int(parts[1].strip())
            except Exception:
                pass

    return ParsedExif(
        captured_at_utc=captured_iso,
        camera_make=str(make).strip() if make else None,
        camera_model=str(model).strip() if model else None,
        lens_model=str(lens).strip() if lens else None,
        focal_length_mm=focal_len,
        iso=iso_val,
        shutter_speed=shutter_str,
        aperture=aperture,
        gps_lat=gps_lat,
        gps_lon=gps_lon,
        existing_rating=rating,
        existing_keywords_json=keywords_json,
        image_width=img_w,
        image_height=img_h,
    )


def compute_preview_metrics(
    image_bytes: Optional[bytes] = None,
    image_path: Optional[Path | str] = None,
) -> Tuple[Optional[str], Optional[float]]:
    """
    Compute perceptual hash (pHash) and Laplacian variance sharpness score
    on a resized 512px normalized grayscale preview.
    Returns (phash_str, sharpness_score).
    """
    try:
        if image_bytes:
            img = Image.open(io.BytesIO(image_bytes))
        elif image_path:
            img = Image.open(image_path)
        else:
            return None, None

        img = img.convert("RGB")
        img.thumbnail((512, 512), Image.Resampling.LANCZOS)

        # 1. Compute pHash
        phash_val = str(imagehash.phash(img))

        # 2. Compute Laplacian variance sharpness score on grayscale
        gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
        laplacian = cv2.Laplacian(gray, cv2.CV_64F)
        sharpness = float(laplacian.var())

        return phash_val, round(sharpness, 2)
    except Exception:
        return None, None


def extract_image_dimensions(
    image_bytes: Optional[bytes] = None,
    image_path: Optional[Path | str] = None,
) -> Tuple[Optional[int], Optional[int]]:
    """Extract (width, height) from image bytes or file path without full decoding when possible."""
    try:
        if image_bytes:
            with Image.open(io.BytesIO(image_bytes)) as img:
                return img.size[0], img.size[1]
        elif image_path:
            with Image.open(image_path) as img:
                return img.size[0], img.size[1]
    except Exception:
        pass
    return None, None


class ExifBatchProcessor:
    """
    Manages persistent ExifTool process (-stay_open) with UTF-8 encoding support
    for fast batch metadata extraction and preview extraction.
    """

    def __init__(self, executable: Optional[str] = None) -> None:
        self.executable = executable or find_exiftool_executable()
        self._et: Optional[exiftool.ExifToolHelper] = None

    def __enter__(self) -> "ExifBatchProcessor":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.stop()

    def start(self) -> None:
        """Start persistent ExifTool process."""
        if self._et is None and self.executable:
            try:
                # Initialize ExifToolHelper instance with UTF-8 filename support and group tags
                self._et = exiftool.ExifToolHelper(
                    executable=self.executable,
                    common_args=["-charset", "filename=UTF8", "-G"],
                )
                self._et.run()
            except Exception:
                self._et = None

    def stop(self) -> None:
        """Terminate ExifTool process safely."""
        if self._et is not None:
            try:
                self._et.terminate()
            except Exception:
                pass
            finally:
                self._et = None

    def batch_get_metadata(self, file_paths: List[Path]) -> Dict[str, ParsedExif]:
        """
        Extract metadata in a single batch call for up to 100 files.
        Returns mapping of absolute file path string to ParsedExif.
        """
        results: Dict[str, ParsedExif] = {}
        if not file_paths:
            return results

        str_paths = [str(p) for p in file_paths]

        if self._et is not None and self._et.running:
            try:
                raw_meta = self._et.get_metadata(str_paths)
                for item in raw_meta:
                    source_file = item.get("SourceFile")
                    if source_file:
                        # Exiftool may return forward slashes or backslashes
                        resolved_key = str(Path(source_file).resolve())
                        results[resolved_key] = extract_metadata_from_tags(item)
            except Exception:
                pass

        # Fill any missing files with default empty metadata
        for p in file_paths:
            resolved_p = str(p.resolve())
            if resolved_p not in results:
                results[resolved_p] = ParsedExif()

        return results

    def extract_embedded_preview(self, file_path: Path) -> Optional[bytes]:
        """
        Extract embedded JPEG preview from a RAW photo without demosaicing.
        Tries -PreviewImage first, then falls back to -JpgFromRaw and -OtherImage.
        """
        if self._et is None or not self._et.running:
            return None

        # Tags in order of preference
        preview_tags = ["-PreviewImage", "-JpgFromRaw", "-OtherImage"]
        for tag in preview_tags:
            try:
                output = self._et.execute("-b", tag, str(file_path), raw_bytes=True)
                if isinstance(output, str):
                    output = output.encode("latin1", errors="ignore")
                if output and len(output) > 1024:
                    return output
            except Exception:
                continue
        return None
