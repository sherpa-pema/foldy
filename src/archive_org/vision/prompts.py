"""Wildlife domain prompt builder injecting Nepal/Himalayan fauna context and Phase 1 metadata."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


WILDLIFE_SYSTEM_PROMPT = """You are an expert wildlife photography archivist and ornithologist specializing in South Asian, Himalayan, and Nepal fauna (including birds of the Terai, Annapurna, and Everest regions, snow leopards, red pandas, tigers, rhinos, pheasants, and raptors).

Your task is to analyze media assets (photos and videos) and provide strict, structured archival metadata.
- For videos with audio: Analyze the video using what you see in the timestamped frames and what you hear in the audio track (calls, songs, river ambient, wind, speech).
- Identify animal and bird species with scientific rigor. Never hallucinate or guess a specific species when unsure. If uncertain, provide a broader group name (e.g., "eagle", "pheasant", "babbler", "deer") and set species_confidence accordingly (< 0.6). Use "unknown" or "none" for non-wildlife scenes.
- Assess visual aesthetic quality conservatively from 1 to 5 (5 = National Geographic / award-winning hero quality).
- Generate a concise, descriptive-only filename stem in 'suggested_filename' (lowercase snake_case, letters and underscores only, max 50 chars, no date prefix, no extension, e.g. 'snow_leopard_stalking_ridge' or 'impeyan_pheasant_perched').
- Output MUST be valid JSON adhering strictly to the requested schema. Do not output conversational filler or prose outside the JSON."""


def build_system_prompt(
    has_audio: bool = False,
    species_glossary: Optional[List[str]] = None,
    location_hints: Optional[List[str]] = None,
) -> str:
    """Return tailored system instructions based on media modalities and domain glossary."""
    parts = [WILDLIFE_SYSTEM_PROMPT]
    if species_glossary:
        parts.append(
            "Preferred Species Glossary (use these exact common names ONLY when visually or audibly supported; never guess): "
            + ", ".join(species_glossary)
        )
    if location_hints:
        parts.append(
            "Regional Location Context (for folder/habitat awareness): "
            + ", ".join(location_hints)
        )
    if has_audio:
        parts.append(
            "Note: An audio track is attached to this input. Pay close attention to calls, background ambience, and field speech."
        )
    return "\n".join(parts)


def build_user_prompt(
    metadata: Dict[str, Any],
    frame_timestamps: Optional[List[float]] = None,
    has_audio: bool = False,
    is_audio_silent: bool = True,
) -> str:
    """
    Construct user prompt containing deterministic Phase 1 EXIF, location,
    folder context, and timestamp cues for LFM3 Omni.
    """
    lines: List[str] = [
        "Please analyze this wildlife media asset and generate archival JSON tags.",
        "",
        "Asset Context & Ingest Metadata:",
        f"- File Name: {metadata.get('file_name', 'unknown')}",
        f"- Media Type: {metadata.get('media_type', 'photo')}",
    ]

    folder_hint = metadata.get("original_folder_hint")
    if folder_hint:
        lines.append(f"- Folder / Expedition Context: {folder_hint}")

    captured_at = metadata.get("captured_at_utc")
    if captured_at:
        lines.append(f"- Captured Date (UTC): {captured_at}")

    camera = metadata.get("camera_model") or metadata.get("camera_make")
    if camera:
        lines.append(f"- Camera: {camera}")

    lens = metadata.get("lens_model")
    if lens:
        lines.append(f"- Lens: {lens}")

    focal = metadata.get("focal_length_mm")
    if focal is not None:
        lines.append(f"- Focal Length: {focal:.1f} mm")

    lat = metadata.get("gps_lat")
    lon = metadata.get("gps_lon")
    if lat is not None and lon is not None:
        lines.append(f"- GPS Coordinates: {lat:.5f}, {lon:.5f}")

    rating = metadata.get("existing_rating", 0)
    if rating:
        lines.append(f"- Existing Photographer Star Rating: {rating} / 5")

    duration = metadata.get("duration_sec")
    if duration:
        lines.append(f"- Video Duration: {duration:.1f} seconds")
        if metadata.get("is_high_fps"):
            lines.append("- Frame Rate: High Speed / Slow-Motion capable (>= 50 fps)")

    if frame_timestamps:
        ts_str = ", ".join(f"{ts:.2f}s" for ts in frame_timestamps)
        lines.append(f"- Visual Frame Timestamps: [{ts_str}]")

    if has_audio and not is_audio_silent:
        lines.append("- Audio Track: Extracted 16kHz audio stream is attached to this request.")
    elif has_audio and is_audio_silent:
        lines.append("- Audio Track: Audio track present but verified silent/empty.")
    else:
        lines.append("- Audio Track: None (still photo or silent video).")

    lines.append("")
    lines.append("Return the complete archival metadata in strict JSON format matching the schema.")
    return "\n".join(lines)
