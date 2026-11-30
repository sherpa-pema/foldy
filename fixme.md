# FIXME & Pending Implementation Notes

## Phase 1 Status & Edge Cases (Completed & Verified)
- [x] **ExifTool Installation & Detection**: Installed ExifTool v13.64 via Winget (`OliverBetz.ExifTool`). Added automatic Windows discovery fallback in `find_exiftool_executable()` to dynamically locate `~\AppData\Local\Programs\ExifTool\exiftool.exe` and inject it into `os.environ["PATH"]`.
- [x] **PyExifTool Constructor & Windows UTF-8**: Resolved PyExifTool parameter binding (`executable` keyword rather than `executable_`) to prevent unhandled `FileNotFoundError` in `ExifTool.__del__`. Configured `-charset filename=UTF8` persistent `-stay_open` batch mode.
- [x] **Embedded RAW Preview Extraction Fallback**: Implemented `-PreviewImage` -> `-JpgFromRaw` -> `-OtherImage` extraction pipeline, extracting JPEG previews in memory without demosaicing RAW files.
- [x] **Burst Clustering & Hero Selection**: Implemented sliding 2.0s time window + perceptual hash distance (<= 10) clustering with OpenCV Laplacian variance sharpness scoring. Elects single sharpest frame as hero (or top 2 for bursts >= 10 frames), setting other frames to `omni_tag_status = 'skipped_non_hero'`.
- [x] **Stem Grouping**: Atomically groups matching RAW (`.arw`, `.cr3`, `.nef`, etc.), photos (`.jpg`), and sidecars (`.xmp`, `.thm`, `.lrv`) sharing a directory and stem into `asset_groups`.
- [x] **Cross-Drive BLAKE3 Deduplication**: Streams files in 4MB chunks to calculate hashes. Marks exact duplicates as `is_duplicate_of_asset_id` pointing to canonical asset, saving downstream VLM compute.
- [x] **Video & Audio Probing**: Subprocess `ffprobe` captures video dimensions, codecs, framerate, duration, and audio presence/codec details for Phase 2 multimodal processing.
- [x] **Strict Read-Only Verification**: Tests assert identical mtime, size, and BLAKE3 hashes for all source files before and after ingestion. Re-running `archive-org scan` skips all ingested files cleanly in 0 seconds.

## Phase 2 Status & Findings (Completed & Verified)
- [x] **Model Discovery (`server.py`)**: Successfully discovers `LFM3-Omni-2B-F16.gguf` (3.23 GB) and `mmproj-LFM3-Omni-2B-F16.gguf` (905.8 MB) in `C:\Users\Chungba Sherpa\.lmstudio\models\LiquidAI\LFM3-Omni-2B-GGUF`.
- [x] **Port Isolation**: Configured `llama-server` to run on port 4212 (`http://127.0.0.1:4212/v1`) by default to prevent conflicts with other local LLM services (such as text-only servers running on default port 8080).
- [x] **Audio Rejection & Vision Fallback (`client.py`)**: Built-in automatic fallback so that if `llama-server` rejects `input_audio` payloads with a 400/500 error, the client logs a warning, falls back to vision-only on the same asset, and continues the batch without halting.
- [x] **Audio Silence Gate (`prep.py`)**: Computes RMS dBFS on extracted 16kHz mono WAV clips. Bypasses sending audio payload when track amplitude is below `-45.0 dBFS` to save context tokens.
- [x] **Scoped Temp Media Cleanup**: All normalized 768px JPEGs and WAV audio files are stored in scoped subdirectories within `data/tmp_media/` and wiped immediately upon context exit. Zero temporary media files remain after runs.
- [x] **Zero-Compute Tag Inheritance (`pipeline.py`, `search_archive`)**: Burst non-hero frames (`skipped_non_hero`) and duplicate copies (`skipped_duplicate`) resolve species, aesthetic score, and captions directly from their hero/canonical asset via SQL `COALESCE` without redundant LLM calls.
- [x] **Interactive CLI Commands**: Implemented `archive-org omni-cmd`, `archive-org omni-check`, `archive-org tag`, and `archive-org search`.

## Phase 3 Status & Verification (Completed & Verified)
- [x] **Zero-Terminal Double-Click Launcher (`Launch_Archive_UI.bat`)**: Launches studio on port 8848, checks `/api/system/health`, and automatically opens the user's default web browser. Handles path spaces safely.
- [x] **FastAPI & Uvicorn Backend (`src/archive_org/ui/app.py`)**:
  - `GET /` serves single-page app static bundle (`index.html`, `styles.css`, `app.js`).
  - `GET /api/system/health` checks Python, ExifTool, FFmpeg, FFprobe, SQLite FTS5, and LFM3 Omni model presence + aggregates archive KPIs.
  - `POST /api/system/pick-folder` runs `picker.py` in standalone subprocess with `-topmost`, resolving Windows volume serial and pre-populating registered drive labels.
  - `POST /api/system/resolve-path` validates directory paths and returns volume serial and suggested label.
  - `GET /api/system/available-drives` detects and returns mounted Windows drives with free space in GB.
  - `GET /api/drives` aggregates drive health, online/offline mount detection, duplicate byte savings, and burst compression ratios.
  - `GET /api/assets` supports FTS5 queries, category/media/score filters, pagination, and zero-compute tag inheritance.
  - `GET /api/media/{id}/thumb` & `preview`: generates and caches 480px and 1600px JPEGs in `data/thumb_cache/`, falling back to clean offline drive SVG placeholder.
  - `GET /api/media/{id}/video`: streams video with HTTP `Accept-Ranges: bytes`.
  - `POST /api/media/{id}/reveal`: launches Windows File Explorer selecting target media file.
- [x] **Subprocess Engine Controller (`src/archive_org/ui/engine.py`)**:
  - Managed start/stop lifecycle with `CREATE_NO_WINDOW`.
  - Captures up to 80 lines of engine logs.
  - Multimodal self-test endpoint (`POST /api/engine/self-test`) tests in-memory vision + 16kHz audio.
- [x] **Background Job Runner (`src/archive_org/ui/jobs.py`)**:
  - Thread-safe single-job manager with cooperative cancellation (`cancel_event`).
  - Server-Sent Events (`/api/jobs/stream`) broadcasts real-time progress, speed, ETA, and live card previews.
- [x] **Minimalistic Dark UI Design**:
  - Matte charcoal (`#0E1013`), card surfaces (`#16191F`), golden amber (`#E2A45B`), and emerald safe badges.
  - Rich lightbox inspector with video playback, clickable video highlights seeking to timestamps, audio insights box, and EXIF strip.
- [x] **Full Pytest Suite**: 27/27 unit and integration tests passing (`tests/test_burst.py`, `tests/test_db.py`, `tests/test_ingest.py`, `tests/test_vision.py`, `tests/test_ui_api.py`, `tests/test_phase_a.py`).

## Codebase Audit & Hardening — Phase A: Core Reliability & High-Risk Bug Fixes (Completed & Verified)
- [x] **Config Parser & Paths (`src/archive_org/config.py`)**:
  - Wired `server_bin` into `load_config()` with path expansion via `os.path.expandvars(os.path.expanduser(...))`.
  - Dynamic `model_dir` default resolved using `Path.home()`.
- [x] **FTS5 Search Query Sanitizer (`src/archive_org/db/fts.py`)**:
  - Implemented `sanitize_fts5_query()` to sanitize raw user search input.
  - Converts problematic queries (hyphenated focal lengths like `70-200mm`, quotes, parentheses, booleans) into safe prefix MATCH tokens (`"70"* "200mm"*`).
  - Added `try...except sqlite3.OperationalError` guards in `search_archive()` and `GET /api/assets` preventing HTTP 500 errors.
- [x] **Datetime Normalization in Bursts (`src/archive_org/ingest/burst.py`)**:
  - Updated `parse_timestamp()` to normalize all datetimes to UTC-aware (`replace(tzinfo=timezone.utc)` for naive, `astimezone(timezone.utc)` for aware).
  - Eliminates `TypeError: can't compare/subtract offset-naive and offset-aware datetimes` during burst clustering.
- [x] **ExifTool Batch Processor Method Fixes (`src/archive_org/ingest/exif.py`)**:
  - Switched `ExifBatchProcessor` to `exiftool.ExifToolHelper`.
  - Replaced non-existent `.start()` with `.run()`.
  - Replaced non-existent `.get_metadata_batch()` with `.get_metadata()`.
  - Replaced non-existent `.execute_bytes()` with `.execute("-b", tag, str(file_path), raw_bytes=True)`.
- [x] **Verified with New Test Suite (`tests/test_phase_a.py`)**: All 5 new tests pass, bringing total passing tests to 27/27.

## Phase 4 Integration Hooks (Future Organizer & Relocation)
- [ ] **Phase 4 (Non-Destructive Organizer & Relocation)**:
  - Plan generation and user dry-run confirmation UI before disk writes.
  - Group-atomic moves (`asset_groups`) keeping RAW + JPG + sidecars strictly synchronized.
  - Two-way rename journal (`rename_journal` table) with full undo/rollback capabilities.
  - Smart folder hierarchy structuring based on Phase 2 tags (e.g. `YYYY/YYYY-MM_Species/` or rating-based curation).
