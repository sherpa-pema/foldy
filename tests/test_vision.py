"""Comprehensive unit and integration tests for Phase 2: Liquid LFM3 Omni 2B multimodal tagging & search."""

from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from PIL import Image
import httpx
from pydantic import ValidationError

from archive_org.config import AppConfig, OmniConfig
from archive_org.db.connection import DatabaseManager
from archive_org.ingest.hasher import compute_blake3_hash
from archive_org.ingest.pipeline import IngestAgent
from archive_org.vision.client import OmniClient, clean_json_response
from archive_org.vision.pipeline import OmniVisionAgent, search_archive
from archive_org.vision.prep import (
    MediaPreprocessor,
    PreparedFrame,
    compute_audio_rms_dbfs,
    normalize_image_to_jpeg_b64,
)
from archive_org.vision.prompts import build_system_prompt, build_user_prompt
from archive_org.vision.schemas import OmniAssetTag, VideoHighlight
from archive_org.vision.server import discover_model_files, parse_host_and_port


# ---------------------------------------------------------
# Test Preprocessing: Photo & Video
# ---------------------------------------------------------

def test_photo_preprocessing_resizing(tmp_path: Path) -> None:
    # Create large 1600x1200 test image
    img_path = tmp_path / "large_photo.jpg"
    img = Image.new("RGB", (1600, 1200), color=(100, 150, 200))
    img.save(img_path, format="JPEG", quality=90)

    config = OmniConfig(max_image_edge_px=768)
    prep = MediaPreprocessor(config, tmp_root=tmp_path / "tmp_cache")

    chunk = prep.prepare_photo(img_path, media_type="photo")
    assert len(chunk.frames) == 1
    frame = chunk.frames[0]
    assert frame.timestamp_sec == 0.0

    # Verify resized dimension <= 768
    with Image.open(io.BytesIO(frame.image_bytes)) as resized:
        w, h = resized.size
        assert max(w, h) <= 768
        assert max(w, h) == 768


def test_audio_rms_dbfs_and_silence_detection(tmp_path: Path) -> None:
    # 1. Loud 1kHz sine wave (~ -3 dBFS)
    t = np.linspace(0, 1.0, 16000, endpoint=False)
    loud_samples = (np.sin(2 * np.pi * 1000 * t) * 25000).astype(np.int16)
    buf_loud = io.BytesIO()
    with wave.open(buf_loud, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(loud_samples.tobytes())

    dbfs_loud = compute_audio_rms_dbfs(buf_loud.getvalue())
    assert dbfs_loud > -10.0  # Around -2.3 dBFS

    # 2. Pure silence (all zeroes)
    silent_samples = np.zeros(16000, dtype=np.int16)
    buf_silent = io.BytesIO()
    with wave.open(buf_silent, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(silent_samples.tobytes())

    dbfs_silent = compute_audio_rms_dbfs(buf_silent.getvalue())
    assert dbfs_silent <= -80.0


# ---------------------------------------------------------
# Test Schemas & JSON Fence Cleaning
# ---------------------------------------------------------

def test_clean_json_response() -> None:
    raw_markdown = "```json\n{\n  \"category\": \"wildlife_mammal\"\n}\n```"
    assert clean_json_response(raw_markdown) == '{\n  "category": "wildlife_mammal"\n}'

    plain = '{"species_common": "Tiger"}'
    assert clean_json_response(plain) == plain


def test_omni_asset_tag_validation() -> None:
    valid_data = {
        "category": "wildlife_mammal",
        "species_common": "Snow Leopard",
        "species_confidence": 0.95,
        "behavior": "walking_or_running",
        "lighting_mood": "misty_dawn",
        "shot_framing": "medium_habitat",
        "aesthetic_score": 5,
        "reel_worthy": True,
        "visual_caption": "A snow leopard traverses a rocky Himalayan ridge during misty dawn.",
        "suggested_filename": "snow_leopard_ridge_dawn",
        "audio_summary": "Wind howling across high altitude ridge.",
        "audio_events": ["wind", "gravel_footsteps"],
        "speech_transcript": "",
        "has_useful_ambient_audio": True,
        "highlights": [
            {
                "start_sec": 1.5,
                "end_sec": 5.0,
                "action_summary": "Snow leopard leaping across crevasse",
                "audio_note": "Wind sound",
                "highlight_score": 9.5,
            }
        ],
    }

    tag = OmniAssetTag.model_validate(valid_data)
    assert tag.species_common == "Snow Leopard"
    assert tag.aesthetic_score == 5
    assert len(tag.highlights) == 1

    # Invalid aesthetic score (> 5)
    invalid_data = dict(valid_data, aesthetic_score=6)
    with pytest.raises(ValidationError):
        OmniAssetTag.model_validate(invalid_data)


# ---------------------------------------------------------
# Test Client Multimodal & Audio Degradation Fallback
# ---------------------------------------------------------

def test_client_audio_rejection_fallback() -> None:
    config = OmniConfig(server_url="http://mock-server:8080/v1")
    frame = PreparedFrame(timestamp_sec=0.0, image_bytes=b"dummy", b64_data="aW1n")

    sample_response_content = json.dumps({
        "category": "wildlife_bird",
        "species_common": "Himalayan Monal",
        "species_confidence": 0.88,
        "behavior": "portrait",
        "lighting_mood": "bright_daylight",
        "shot_framing": "tight_closeup",
        "aesthetic_score": 4,
        "reel_worthy": False,
        "visual_caption": "Close-up portrait of a male Himalayan Monal showing iridescent plumage.",
        "suggested_filename": "himalayan_monal_portrait",
        "audio_summary": "",
        "audio_events": [],
        "speech_transcript": "",
        "has_useful_ambient_audio": False,
        "highlights": [],
    })

    success_resp = MagicMock()
    success_resp.status_code = 200
    success_resp.json.return_value = {
        "choices": [{"message": {"content": sample_response_content}}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
    }

    # Simulate server failing on audio input with 400
    audio_error_resp = MagicMock()
    audio_error_resp.status_code = 400
    audio_error_resp.text = "Bad Request: input_audio not supported"

    http_error = httpx.HTTPStatusError("400 Error", request=MagicMock(), response=audio_error_resp)

    with OmniClient(config) as client:
        # First call raises HTTPStatusError (audio rejected), second call returns success_resp (vision only)
        with patch.object(client.client, "post", side_effect=[http_error, success_resp]) as mock_post:
            tag, raw_json, metrics = client.generate_tags(
                system_prompt="System prompt",
                user_prompt="User prompt",
                frames=[frame],
                audio_b64="YXVkaW8=",  # base64 audio
            )

            assert mock_post.call_count == 2
            assert client.audio_disabled_fallback is True
            assert tag.species_common == "Himalayan Monal"
            assert metrics["audio_included"] is False


# ---------------------------------------------------------
# Test End-to-End Tagging, Resumability, and Search
# ---------------------------------------------------------

def test_end_to_end_tagging_and_search(synthetic_drive: Path, tmp_path: Path) -> None:
    db_path = tmp_path / "test_phase2.db"
    db_mgr = DatabaseManager(db_path)
    config = AppConfig()
    config.database.path = str(db_path)
    config.database.tmp_media_dir = str(tmp_path / "tmp_media")

    # 1. Ingest synthetic media first
    ingest_agent = IngestAgent(db_mgr, config)
    stats = ingest_agent.ingest_drive(synthetic_drive, drive_label="TEST_DRIVE_01")
    assert stats.total_scanned >= 8

    # Record directory state before tagging to verify Strict Read-Only Rule
    files_before = {}
    for p in synthetic_drive.rglob("*"):
        if p.is_file():
            files_before[p.as_posix()] = (p.stat().st_size, p.stat().st_mtime, compute_blake3_hash(p))

    # Mock LFM3 Omni responses based on prompt keywords
    def mock_generate_tags(system_prompt: str, user_prompt: str, frames: Any, audio_b64: Any = None, retries: int = 1) -> Any:
        if "Cheetah" in user_prompt or "cheetah" in user_prompt or "burst" in user_prompt:
            tag_dict = {
                "category": "wildlife_mammal",
                "species_common": "Cheetah",
                "species_confidence": 0.94,
                "behavior": "walking_or_running",
                "lighting_mood": "bright_daylight",
                "shot_framing": "medium_habitat",
                "aesthetic_score": 5,
                "reel_worthy": True,
                "visual_caption": "Adult cheetah sprinting across the open savannah.",
                "suggested_filename": "cheetah_sprinting_savannah",
                "audio_summary": "",
                "audio_events": [],
                "speech_transcript": "",
                "has_useful_ambient_audio": False,
                "highlights": [],
            }
        elif "Lion" in user_prompt or "lion" in user_prompt:
            tag_dict = {
                "category": "wildlife_mammal",
                "species_common": "Lion",
                "species_confidence": 0.98,
                "behavior": "resting",
                "lighting_mood": "golden_hour",
                "shot_framing": "tight_closeup",
                "aesthetic_score": 4,
                "reel_worthy": True,
                "visual_caption": "Resting male lion resting in golden hour light.",
                "suggested_filename": "male_lion_resting_golden_hour",
                "audio_summary": "",
                "audio_events": [],
                "speech_transcript": "",
                "has_useful_ambient_audio": False,
                "highlights": [],
            }
        else:
            tag_dict = {
                "category": "wildlife_bird",
                "species_common": "Common Pheasant",
                "species_confidence": 0.75,
                "behavior": "scenic_still",
                "lighting_mood": "bright_daylight",
                "shot_framing": "wide_establishing",
                "aesthetic_score": 3,
                "reel_worthy": False,
                "visual_caption": "Wildlife scene in natural habitat.",
                "suggested_filename": "common_pheasant_habitat",
                "audio_summary": "Bird chirp audible in distance." if audio_b64 else "",
                "audio_events": ["bird_call"] if audio_b64 else [],
                "speech_transcript": "",
                "has_useful_ambient_audio": bool(audio_b64),
                "highlights": [
                    {
                        "start_sec": 0.0,
                        "end_sec": 1.0,
                        "action_summary": "Bird movement across frame",
                        "audio_note": "Chirp sound",
                        "highlight_score": 7.0,
                    }
                ],
            }
        return OmniAssetTag.model_validate(tag_dict), tag_dict, {"latency_ms": 25.0}

    vision_agent = OmniVisionAgent(db_mgr, config)

    with patch.object(OmniClient, "generate_tags", side_effect=mock_generate_tags):
        # 2. Run tagging
        prog1 = vision_agent.tag_archive(drive_label="TEST_DRIVE_01")
        assert prog1.completed > 0
        assert prog1.errors == 0

        # 3. Resumability: Second run should process 0 assets because all are 'done'
        prog2 = vision_agent.tag_archive(drive_label="TEST_DRIVE_01")
        assert prog2.total == 0
        assert prog2.completed == 0

    # 4. Search Verification & Burst Tag Inheritance
    with db_mgr.transaction() as conn:
        # FTS5 search on caption text 'sprinting'
        sprinting_results = search_archive(conn, query="sprinting")
        assert len(sprinting_results) >= 1
        assert any(r["species_common"] == "Cheetah" for r in sprinting_results)

        # Structured search for species 'Lion'
        lion_results = search_archive(conn, species="Lion")
        assert len(lion_results) >= 1
        assert lion_results[0]["species_common"] == "Lion"

        # Verify burst non-heroes inherited tag from burst hero
        cur = conn.cursor()
        cur.execute(
            """
            SELECT a.file_name, a.is_burst_hero, a.omni_tag_status,
                   COALESCE(t.species_common, ht.species_common) as resolved_species
            FROM assets a
            LEFT JOIN omni_tags t ON a.id = t.asset_id
            LEFT JOIN bursts b ON a.burst_id = b.id
            LEFT JOIN omni_tags ht ON b.hero_asset_id = ht.asset_id
            WHERE a.file_name LIKE 'burst_0%.jpg'
            """
        )
        burst_rows = cur.fetchall()
        for r in burst_rows:
            # All 4 frames must resolve to Cheetah!
            assert r["resolved_species"] == "Cheetah"

        # Verify video_segments populated
        cur.execute("SELECT COUNT(*) FROM video_segments")
        seg_count = cur.fetchone()[0]
        assert seg_count >= 1

    # 5. Verify Temp Cache Cleanliness: data/tmp_media should have no leftover directories/files
    tmp_media_path = Path(config.database.tmp_media_dir)
    leftovers = list(tmp_media_path.glob("omni_prep_*"))
    assert len(leftovers) == 0, f"Temporary directories were not cleaned up: {leftovers}"

    # 6. Verify Strict Read-Only Rule: assert 100% identical files on the source drive
    files_after = {}
    for p in synthetic_drive.rglob("*"):
        if p.is_file():
            files_after[p.as_posix()] = (p.stat().st_size, p.stat().st_mtime, compute_blake3_hash(p))
    assert files_before == files_after, "Strict Read-Only Rule violated: source media files were altered!"
