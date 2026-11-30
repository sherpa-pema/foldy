"""Tests for Phase A: Core Reliability & High-Risk Bug Fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from archive_org.config import AppConfig, OmniConfig, load_config
from archive_org.db.fts import sanitize_fts5_query
from archive_org.ingest.burst import parse_timestamp
from archive_org.ingest.exif import ExifBatchProcessor


# -----------------------------------------------------------------------------
# 1. Config & server_bin tests
# -----------------------------------------------------------------------------

def test_config_omni_server_bin_and_defaults(tmp_path: Path):
    """Verify that server_bin is properly parsed from config and model_dir is dynamic."""
    # Test default
    default_cfg = AppConfig()
    assert default_cfg.omni.model_dir.startswith(str(Path.home()))

    # Test loading YAML with explicit server_bin
    yaml_content = """
database:
  path: "data/test.db"
omni:
  server_bin: "/custom/bin/llama-server"
  model_dir: "~/my_models"
  server_url: "http://127.0.0.1:9999/v1"
"""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml_content, encoding="utf-8")

    cfg = load_config(cfg_file)
    assert cfg.omni.server_bin == "/custom/bin/llama-server"
    assert not cfg.omni.model_dir.startswith("~")  # expanded
    assert cfg.omni.server_url == "http://127.0.0.1:9999/v1"


# -----------------------------------------------------------------------------
# 2. FTS5 Query Sanitization tests
# -----------------------------------------------------------------------------

def test_fts5_sanitization_tokens():
    """Verify FTS5 sanitizer converts problematic user queries into valid MATCH tokens."""
    assert sanitize_fts5_query("") == ""
    assert sanitize_fts5_query("   ") == ""
    assert sanitize_fts5_query("None") == '"None"*'

    # Hyphenated lens names (previously caused fts5: syntax error near "-")
    sanitized_lens = sanitize_fts5_query("70-200mm")
    assert sanitized_lens == '"70"* "200mm"*'

    # Quotes and special syntax
    sanitized_quotes = sanitize_fts5_query('"snow leopard" (cub)')
    assert sanitized_quotes == '"snow"* "leopard"* "cub"*'

    # Complex camera model / aperture query
    sanitized_cam = sanitize_fts5_query("Sony A1 f/2.8 400mm")
    assert sanitized_cam == '"Sony"* "A1"* "f"* "2"* "8"* "400mm"*'


def test_fts5_sqlite_execution():
    """Verify that sanitized queries execute against real SQLite FTS5 table without crashing."""
    conn = sqlite3.connect(":memory:")
    conn.execute("""
        CREATE VIRTUAL TABLE test_fts USING fts5(
            asset_id UNINDEXED,
            species_common,
            visual_caption
        )
    """)
    conn.execute(
        "INSERT INTO test_fts (asset_id, species_common, visual_caption) VALUES (?, ?, ?)",
        (1, "Snow Leopard", "Captured with Sony 70-200mm f/2.8 lens in Ladakh"),
    )
    conn.commit()

    # Raw search with hyphen would fail in un-sanitized SQLite FTS5
    # Sanitized search MUST succeed and return the matching row
    query_raw = "70-200mm"
    safe_q = sanitize_fts5_query(query_raw)
    assert safe_q != ""

    cur = conn.cursor()
    cur.execute("SELECT asset_id FROM test_fts WHERE test_fts MATCH ?", (safe_q,))
    rows = cur.fetchall()
    assert len(rows) == 1
    assert int(rows[0][0]) == 1

    # Search with parentheses/quotes that would crash raw FTS5
    safe_q2 = sanitize_fts5_query('("Sony" & leopard)')
    cur.execute("SELECT asset_id FROM test_fts WHERE test_fts MATCH ?", (safe_q2,))
    rows2 = cur.fetchall()
    assert len(rows2) == 1


# -----------------------------------------------------------------------------
# 3. Datetime Normalization in Bursts
# -----------------------------------------------------------------------------

def test_burst_parse_timestamp_mixed_awareness():
    """Verify that parse_timestamp normalizes both naive and aware timestamps into UTC."""
    # Naive timestamp (from camera EXIF)
    ts_naive = "2026-11-20T10:15:30"
    dt_naive = parse_timestamp(ts_naive)
    assert dt_naive is not None
    assert dt_naive.tzinfo == timezone.utc

    # UTC timestamp with Z
    ts_utc_z = "2026-11-20T10:15:31Z"
    dt_utc_z = parse_timestamp(ts_utc_z)
    assert dt_utc_z is not None
    assert dt_utc_z.tzinfo == timezone.utc

    # Timestamp with non-UTC offset (e.g. Kathmandu +05:45)
    ts_offset = "2026-11-20T16:00:30+05:45"
    dt_offset = parse_timestamp(ts_offset)
    assert dt_offset is not None
    assert dt_offset.tzinfo == timezone.utc

    # Subtracting and sorting mixed timestamps MUST NOT raise TypeError
    delta = (dt_utc_z - dt_naive).total_seconds()
    assert delta == 1.0

    sorted_dts = sorted([dt_utc_z, dt_naive, dt_offset])
    assert len(sorted_dts) == 3


# -----------------------------------------------------------------------------
# 4. ExifBatchProcessor Interface
# -----------------------------------------------------------------------------

def test_exif_batch_processor_methods(tmp_path: Path):
    """Verify ExifBatchProcessor uses correct pyexiftool helper methods."""
    with patch("exiftool.ExifToolHelper") as mock_helper_cls:
        mock_instance = MagicMock()
        mock_instance.running = True
        mock_instance.get_metadata.return_value = [
            {"SourceFile": str(tmp_path / "test.jpg"), "EXIF:Make": "Sony"}
        ]
        mock_instance.execute.return_value = b"\xff\xd8\xff" + b"A" * 2000
        mock_helper_cls.return_value = mock_instance

        processor = ExifBatchProcessor(executable="dummy_exiftool.exe")
        processor.start()

        # Check start calls run() instead of start()
        mock_instance.run.assert_called_once()

        # Check metadata batch retrieval calls get_metadata()
        dummy_file = tmp_path / "test.jpg"
        dummy_file.write_text("fake image", encoding="utf-8")
        meta = processor.batch_get_metadata([dummy_file])
        assert str(dummy_file.resolve()) in meta
        mock_instance.get_metadata.assert_called_once()

        # Check preview extraction calls execute with raw_bytes=True
        preview = processor.extract_embedded_preview(dummy_file)
        assert preview is not None
        assert len(preview) > 1000
        mock_instance.execute.assert_called_with("-b", "-PreviewImage", str(dummy_file), raw_bytes=True)

        processor.stop()
        mock_instance.terminate.assert_called_once()
