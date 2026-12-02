"""Pydantic v2 models for strict Liquid LFM3 Omni 2B multimodal output."""

from __future__ import annotations

from typing import Any, Dict, List, Literal
from pydantic import BaseModel, Field


CategoryType = Literal[
    "wildlife_bird",
    "wildlife_mammal",
    "wildlife_reptile_amphibian",
    "wildlife_insect",
    "landscape",
    "behind_the_scenes",
    "family_personal",
    "reject_blurry_or_blank",
]

BehaviorType = Literal[
    "in_flight",
    "perched",
    "hunting_or_feeding",
    "walking_or_running",
    "grazing",
    "resting",
    "portrait",
    "interaction",
    "scenic_still",
    "human_activity",
    "other",
]

LightingMoodType = Literal[
    "golden_hour",
    "misty_dawn",
    "bright_daylight",
    "overcast",
    "shade_forest",
    "dusk_blue_hour",
    "night",
    "indoor",
]

ShotFramingType = Literal[
    "tight_closeup",
    "medium_habitat",
    "wide_establishing",
    "panning_action",
    "aerial_or_high_angle",
]


class VideoHighlight(BaseModel):
    start_sec: float = Field(..., description="Start timestamp of the highlight in seconds")
    end_sec: float = Field(..., description="End timestamp of the highlight in seconds")
    action_summary: str = Field(..., description="Brief action description in this highlight segment")
    audio_note: str = Field(..., description="Notable sound or audio in this highlight segment")
    highlight_score: float = Field(..., description="Excitement or quality score from 1.0 to 10.0")


class OmniAssetTag(BaseModel):
    category: CategoryType = Field(
        ...,
        description="Broad category of the subject matter",
    )
    species_common: str = Field(
        ...,
        description="Common English name of the animal or bird, or 'unknown' / 'none' if non-wildlife or unsure",
    )
    species_confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Confidence score in species identification (0.0 to 1.0)",
    )
    behavior: BehaviorType = Field(
        ...,
        description="Observed behavior or activity of the main subject",
    )
    lighting_mood: LightingMoodType = Field(
        ...,
        description="Lighting condition and atmosphere of the scene",
    )
    shot_framing: ShotFramingType = Field(
        ...,
        description="Photographic framing or camera perspective",
    )
    aesthetic_score: int = Field(
        ...,
        ge=1,
        le=5,
        description="Visual quality score (1 = blurry/accidental, 5 = hero NatGeo worthy)",
    )
    reel_worthy: bool = Field(
        ...,
        description="True if visually dynamic or compelling enough for a highlight reel",
    )
    visual_caption: str = Field(
        ...,
        description="1-2 factual sentences describing subject, action, habitat, and composition",
    )
    suggested_filename: str = Field(
        ...,
        min_length=3,
        description=(
            "Required concise descriptive-only filename stem (lowercase snake_case, 3-50 chars, no date prefix, no extension) "
            "describing subject and action/setting, e.g. 'snow_leopard_stalking_ridge' or 'impeyan_pheasant_perched'"
        ),
    )
    audio_summary: str = Field(
        default="",
        description="Concise description of sounds heard (empty for photos or silent videos)",
    )
    audio_events: List[str] = Field(
        default_factory=list,
        description="List of detected audio events (e.g. bird_call, river_water, wind, human_speech)",
    )
    speech_transcript: str = Field(
        default="",
        description="Verbatim transcription of any audible human speech or field voice notes",
    )
    has_useful_ambient_audio: bool = Field(
        default=False,
        description="True if clean natural soundscape/calls usable in a video reel",
    )
    highlights: List[VideoHighlight] = Field(
        default_factory=list,
        description="Highlight segments for videos (empty for photos)",
    )


def get_omni_tag_json_schema() -> Dict[str, Any]:
    """Generate clean JSON Schema for llama-server structured output mode."""
    return OmniAssetTag.model_json_schema()
