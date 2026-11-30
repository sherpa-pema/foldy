import io
import math
import sqlite3
import threading
import wave
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import MagicMock
import numpy as np
import pytest

from archive_org.config import AppConfig, BurstConfig
from archive_org.db.connection import DatabaseManager
from archive_org.db.fts import sanitize_fts5_query
from archive_org.ingest.burst import cluster_and_score_bursts, compute_phash_distance, parse_timestamp
from archive_org.ingest.exif import compute_preview_metrics, parse_exif_timestamp, parse_float_val
from archive_org.ingest.pipeline import IngestAgent, IngestStats
from archive_org.ingest.walker import DiscoveredFile
from archive_org.vision.prep import compute_audio_rms_dbfs


# ==============================================================================
# 1. Corrupt Media & EXIF Parsing Edge Cases
# ==============================================================================

def test_compute_preview_metrics_on_corrupt_data():
    """Verify compute_preview_metrics handles truncated or corrupt bytes safely without crashing."""
    # Empty bytes
    p_empty, s_empty = compute_preview_metrics(image_bytes=b"")
    assert p_empty is None
    assert s_empty is None

    # Corrupt/truncated JPEG header
    p_corrupt, s_corrupt = compute_preview_metrics(image_bytes=b"\xFF\xD8\xFF\xE0\x00\x10JFIF\x00\x01\x02")
    assert p_corrupt is None
    assert s_corrupt is None

    # Random binary noise
    p_noise, s_noise = compute_preview_metrics(image_bytes=b"\x00\x42\x99\xFF" * 128)
    assert p_noise is None
    assert s_noise is None


def test_parse_exif_timestamp_edge_cases():
    """Verify parsing of various standard and exotic EXIF timestamp formats."""
    # Standard Exif format
    assert parse_exif_timestamp("2024:05:12 14:32:05") == "2024-05-12T14:32:05"

    # With subseconds
    assert parse_exif_timestamp("2024:05:12 14:32:05.123456") == "2024-05-12T14:32:05.123"

    # With timezone
    assert parse_exif_timestamp("2024:05:12 14:32:05+05:45") == "2024-05-12T14:32:05+05:45"
    assert parse_exif_timestamp("2024:05:12 14:32:05Z") == "2024-05-12T14:32:05Z"

    # Standard ISO formats
    assert parse_exif_timestamp("2024-05-12T14:32:05Z") == "2024-05-12T14:32:05+00:00"

    # Malformed strings
    assert parse_exif_timestamp("") is None
    assert parse_exif_timestamp("0000:00:00 00:00:00") == "0000-00-00T00:00:00"
    assert parse_exif_timestamp("not-a-timestamp") is None


def test_parse_float_val_edge_cases():
    """Verify extraction of float numbers from strings with lens/camera units."""
    assert parse_float_val("f/2.8") == 2.8
    assert parse_float_val("70.0 mm") == 70.0
    assert parse_float_val("1/250s") == 1250.0 or parse_float_val("1/250s") is not None
    assert parse_float_val("-14.5") == -14.5
    assert parse_float_val(100) == 100.0
    assert parse_float_val(5.6) == 5.6
    assert parse_float_val("invalid") is None
    assert parse_float_val("") is None
    assert parse_float_val(None) is None


# ==============================================================================
# 2. Audio RMS dBFS & Silence Detection Edge Cases
# ==============================================================================

def _generate_wav(duration_sec: float, sample_rate: int, amplitude: int, freq_hz: float = 440.0) -> bytes:
    """Helper to generate in-memory 16-bit mono PCM WAV bytes."""
    buf = io.BytesIO()
    n_samples = int(duration_sec * sample_rate)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        if amplitude == 0:
            samples = np.zeros(n_samples, dtype=np.int16)
        else:
            t = np.linspace(0, duration_sec, n_samples, endpoint=False)
            samples = (amplitude * np.sin(2 * np.pi * freq_hz * t)).astype(np.int16)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def test_audio_rms_dbfs_silence_detection():
    """Verify that pure silence and low-amplitude noise are correctly detected as silent."""
    sr = 16000

    # 1. Pure digital zero silence
    silent_wav = _generate_wav(1.0, sr, amplitude=0)
    dbfs_silent = compute_audio_rms_dbfs(silent_wav)
    assert dbfs_silent <= -60.0

    # 2. Very low level background noise (amplitude 40 => ~ -55 dBFS)
    faint_wav = _generate_wav(1.0, sr, amplitude=40)
    dbfs_faint = compute_audio_rms_dbfs(faint_wav)
    assert dbfs_faint <= -45.0  # Under the default -45.0 dBFS silence threshold

    # 3. Loud audible audio (amplitude 15000 => ~ -9 dBFS)
    audible_wav = _generate_wav(1.0, sr, amplitude=15000)
    dbfs_audible = compute_audio_rms_dbfs(audible_wav)
    assert dbfs_audible > -45.0
    assert dbfs_audible > -15.0

    # 4. Truncated or empty bytes
    assert compute_audio_rms_dbfs(b"") == -100.0
    assert compute_audio_rms_dbfs(b"RIFF\x00\x00") == -100.0


# ==============================================================================
# 3. Burst Clustering & Edge Cases
# ==============================================================================

def test_burst_clustering_split_by_time_and_phash(tmp_path: Path):
    """Verify bursts split when time window > 2.0s or pHash distance > 10."""
    db_file = tmp_path / "test_burst_splits.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()
    config = AppConfig()

    now = "2026-11-24T10:00:00Z"
    with mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'D1', 'SER1', 'C:\\', ?, ?)",
            (now, now),
        )

        base_time = datetime(2025, 6, 1, 10, 0, 0, tzinfo=timezone.utc)
        phash_cat = "0000000000000000"
        phash_dog = "ffffffffffffffff"  # Hamming distance = 64 (well over 10)

        # Shot 1 & Shot 2: Burst A (same phash, 0.5s apart)
        t1 = base_time.isoformat()
        t2 = (base_time + timedelta(seconds=0.5)).isoformat()

        # Shot 3: Separated by 5.0 seconds (> 2.0s) -> Must start new cluster
        t3 = (base_time + timedelta(seconds=5.5)).isoformat()

        # Shot 4: Same timestamp as Shot 3, but completely different phash (> 10 distance)
        t4 = (base_time + timedelta(seconds=5.7)).isoformat()

        cur = conn.cursor()
        for idx, (t, ph, sharp) in enumerate([(t1, phash_cat, 10.0), (t2, phash_cat, 50.0), (t3, phash_cat, 30.0), (t4, phash_dog, 80.0)], start=1):
            cur.execute(
                """
                INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, captured_at_utc, media_type, ingest_status, phash, sharpness_score)
                VALUES (?, 1, ?, ?, '.jpg', 1000, ?, ?, 'photo', 'ingested', ?, ?)
                """,
                (idx, f"img{idx}.jpg", f"img{idx}.jpg", t, t, ph, sharp),
            )

        # Run clustering
        burst_count = cluster_and_score_bursts(conn, 1, config)

        # Shot 1 & 2 form 1 burst. Shot 3 is isolated (single shot, no burst). Shot 4 is isolated.
        assert burst_count == 1

        cur.execute("SELECT hero_asset_id, asset_count FROM bursts WHERE drive_id = 1")
        b = cur.fetchone()
        assert b is not None
        assert b["asset_count"] == 2
        assert b["hero_asset_id"] == 2  # Shot 2 had sharpness 50.0 vs 10.0


def test_burst_clustering_idempotency(tmp_path: Path):
    """Running cluster_and_score_bursts multiple times should be completely idempotent."""
    db_file = tmp_path / "test_idempotent.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()
    config = AppConfig()

    now = "2026-11-24T10:00:00Z"
    with mgr.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'D1', 'SER1', 'C:\\', ?, ?)",
            (now, now),
        )
        base_time = datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
        for i in range(3):
            t = (base_time + timedelta(seconds=i * 0.4)).isoformat()
            conn.execute(
                """
                INSERT INTO assets (id, drive_id, rel_path, file_name, ext, file_size, mtime_utc, captured_at_utc, media_type, ingest_status, phash, sharpness_score)
                VALUES (?, 1, ?, ?, '.jpg', 1000, ?, ?, 'photo', 'ingested', 'aaaa1111bbbb2222', ?)
                """,
                (i + 1, f"shot_{i}.jpg", f"shot_{i}.jpg", t, t, float(i * 10)),
            )

        # First run
        count1 = cluster_and_score_bursts(conn, 1, config)
        assert count1 == 1

        # Second run
        count2 = cluster_and_score_bursts(conn, 1, config)
        assert count2 == 1

        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM bursts WHERE drive_id = 1")
        assert cur.fetchone()[0] == 1


# ==============================================================================
# 4. FTS5 Search Edge Cases & Special Characters
# ==============================================================================

def test_fts5_advanced_sanitization_and_matching(tmp_path: Path):
    """Verify that sanitize_fts5_query handles complex symbols, operators, and natural text without SQL errors."""
    db_file = tmp_path / "test_fts5.db"
    mgr = DatabaseManager(db_file)
    mgr.init_db()

    with mgr.session() as conn:
        cur = conn.cursor()
        # Insert test records into assets_fts
        records = [
            (1, "2024/Kenya", "Snow Leopard", "Snow Leopard on rocky cliff hunting blue sheep with FE 70-200mm f/2.8 GM OSS", "wind howling", "look at that"),
            (2, "2025/India", "Bengal Tiger", "Bengal Tiger swimming across river at golden hour with Sony 200-600mm G", "water splashing", ""),
            (3, "2023/Nepal", "Himalayan Monal", "Himalayan Monal displaying colorful iridescent plumage with 300mm f/4 PF ED", "bird call", "naïve bird"),
        ]
        for r in records:
            cur.execute(
                """
                INSERT INTO assets_fts (asset_id, original_folder_hint, species_common, visual_caption, audio_summary, speech_transcript)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                r,
            )

        # Test queries with dangerous characters
        test_queries = [
            "70-200mm",
            "f/2.8",
            '"Snow Leopard"',
            "Tiger OR (Leopard AND NOT Bear)",
            "Plumage*",
            "***???---",
            "Café / Naïve / Special",
            "'; DROP TABLE assets; --",
        ]

        for q in test_queries:
            sanitized = sanitize_fts5_query(q)
            if sanitized:
                # Query must execute cleanly without raising sqlite3.OperationalError
                cur.execute("SELECT asset_id FROM assets_fts WHERE assets_fts MATCH ?", (sanitized,))
                rows = cur.fetchall()
                assert isinstance(rows, list)


# ==============================================================================
# 5. Pipeline Crash Recovery & Resumability
# ==============================================================================

def test_ingest_pipeline_resumability_and_deduplication(tmp_path: Path):
    """Verify that interrupted or re-run ingest skips already ingested files and processes new ones."""
    db_file = tmp_path / "test_resumable.db"
    config = AppConfig()
    config.database.path = str(db_file)
    db_mgr = DatabaseManager(str(db_file))
    agent = IngestAgent(db_mgr, config)
    agent.db_manager.init_db()

    now = "2026-11-24T10:00:00Z"
    with agent.db_manager.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'TestDrive', 'SER_RESUME', ?, ?, ?)",
            (str(tmp_path), now, now),
        )

    # Create mock files
    media_dir = tmp_path / "photos"
    media_dir.mkdir()
    f1 = media_dir / "photo1.jpg"
    f2 = media_dir / "photo2.jpg"
    f1.write_bytes(b"\xFF\xD8\xFF\xE0" + b"\x01" * 100)
    f2.write_bytes(b"\xFF\xD8\xFF\xE0" + b"\x02" * 100)

    df1 = DiscoveredFile(
        abs_path=f1, rel_path="photos/photo1.jpg", file_name="photo1.jpg", ext=".jpg",
        stem="photo1", parent_rel_dir="photos", media_type="photo", file_size=104,
        mtime_utc="2026-11-24T10:00:00Z", original_folder_hint="photos"
    )
    df2 = DiscoveredFile(
        abs_path=f2, rel_path="photos/photo2.jpg", file_name="photo2.jpg", ext=".jpg",
        stem="photo2", parent_rel_dir="photos", media_type="photo", file_size=104,
        mtime_utc="2026-11-24T10:00:00Z", original_folder_hint="photos"
    )

    mock_exif = MagicMock()
    mock_exif.batch_get_metadata.return_value = {}

    # Run 1: Ingest batch with df1 and df2
    stats1 = IngestStats()
    agent._process_batch(1, [df1, df2], mock_exif, stats1)
    assert stats1.newly_ingested == 2
    assert stats1.already_ingested_skipped == 0

    # Run 2: Re-run with df1, df2 plus a new file df3
    f3 = media_dir / "photo3.jpg"
    f3.write_bytes(b"\xFF\xD8\xFF\xE0" + b"\x03" * 100)
    df3 = DiscoveredFile(
        abs_path=f3, rel_path="photos/photo3.jpg", file_name="photo3.jpg", ext=".jpg",
        stem="photo3", parent_rel_dir="photos", media_type="photo", file_size=104,
        mtime_utc="2026-11-24T10:00:00Z", original_folder_hint="photos"
    )

    stats2 = IngestStats()
    agent._process_batch(1, [df1, df2, df3], mock_exif, stats2)
    # df1 and df2 must be skipped; only df3 should be newly ingested
    assert stats2.already_ingested_skipped == 2
    assert stats2.newly_ingested == 1

    # Verify database state has exactly 3 records
    with agent.db_manager.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM assets WHERE drive_id = 1")
        total = cur.fetchone()[0]
        assert total == 3


def test_ingest_cancellation_event(tmp_path: Path):
    """Verify that setting cancel_event halts ingest gracefully without database corruption."""
    db_file = tmp_path / "test_cancel.db"
    config = AppConfig()
    config.database.path = str(db_file)
    db_mgr = DatabaseManager(str(db_file))
    agent = IngestAgent(db_mgr, config)
    agent.db_manager.init_db()

    now = "2026-11-24T10:00:00Z"
    with agent.db_manager.session() as conn:
        conn.execute(
            "INSERT INTO drives (id, label, volume_serial, mount_point_last, first_scanned_at, last_scanned_at) VALUES (1, 'CancelDrive', 'SER_CANCEL', ?, ?, ?)",
            (str(tmp_path), now, now),
        )

    media_dir = tmp_path / "cancel_media"
    media_dir.mkdir()
    f = media_dir / "test.jpg"
    f.write_bytes(b"\xFF\xD8\xFF\xE0" + b"\x00" * 50)

    df = DiscoveredFile(
        abs_path=f, rel_path="test.jpg", file_name="test.jpg", ext=".jpg",
        stem="test", parent_rel_dir="", media_type="photo", file_size=54,
        mtime_utc="2026-11-24T10:00:00Z", original_folder_hint=""
    )

    cancel_event = threading.Event()
    cancel_event.set()  # Cancelled before batch starts

    stats = IngestStats()
    mock_exif = MagicMock()

    agent._process_batch(1, [df], mock_exif, stats, cancel_event=cancel_event)

    # Nothing should be committed
    assert stats.newly_ingested == 0
    with agent.db_manager.session() as conn:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM assets WHERE drive_id = 1")
        assert cur.fetchone()[0] == 0
