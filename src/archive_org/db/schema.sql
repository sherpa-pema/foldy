-- Chungba Wildlife Archive Database Schema
-- Phase 1 Foundation + Pre-created Phase 2/3 Tables

PRAGMA foreign_keys = ON;

-- 1. Drives Table
CREATE TABLE IF NOT EXISTS drives (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT UNIQUE NOT NULL,
    volume_serial TEXT,
    mount_point_last TEXT,
    notes TEXT,
    first_scanned_at TEXT NOT NULL,
    last_scanned_at TEXT NOT NULL
);

-- 2. Asset Groups (locks RAW + JPG + sidecars together for atomic relocation in Phase 3)
CREATE TABLE IF NOT EXISTS asset_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id INTEGER NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    parent_rel_dir TEXT NOT NULL,
    file_stem TEXT NOT NULL,
    UNIQUE(drive_id, parent_rel_dir, file_stem)
);

-- 4. Bursts Table (Defined before assets FK reference or circular FK)
CREATE TABLE IF NOT EXISTS bursts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id INTEGER NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    hero_asset_id INTEGER,
    asset_count INTEGER NOT NULL DEFAULT 0,
    start_utc TEXT,
    end_utc TEXT
);

-- 3. Assets Table
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id INTEGER NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    group_id INTEGER REFERENCES asset_groups(id) ON DELETE SET NULL,
    rel_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    ext TEXT NOT NULL,
    media_type TEXT NOT NULL, -- 'raw_photo', 'photo', 'video', 'sidecar', 'audio_only'
    file_size INTEGER NOT NULL,
    mtime_utc TEXT NOT NULL,
    file_created_at_utc TEXT,
    blake3_hash TEXT,
    is_duplicate_of_asset_id INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    
    -- Camera & EXIF
    captured_at_utc TEXT,
    camera_make TEXT,
    camera_model TEXT,
    lens_model TEXT,
    focal_length_mm REAL,
    iso INTEGER,
    shutter_speed TEXT,
    aperture REAL,
    gps_lat REAL,
    gps_lon REAL,
    existing_rating INTEGER DEFAULT 0,
    existing_keywords_json TEXT,
    original_folder_hint TEXT,
    
    -- Video & Audio Probe
    duration_sec REAL,
    width INTEGER,
    height INTEGER,
    fps REAL,
    video_codec TEXT,
    has_audio INTEGER DEFAULT 0, -- 0 or 1 boolean
    audio_codec TEXT,
    audio_sample_rate INTEGER,
    audio_channels INTEGER,
    is_high_fps INTEGER DEFAULT 0, -- >= 50 fps boolean
    
    -- Burst & Quality
    phash TEXT,
    sharpness_score REAL,
    burst_id INTEGER REFERENCES bursts(id) ON DELETE SET NULL,
    is_burst_hero INTEGER DEFAULT 0, -- 0 or 1 boolean
    
    -- Processing State
    ingest_status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'ingested', 'error'
    omni_tag_status TEXT NOT NULL DEFAULT 'pending', -- 'pending', 'done', 'skipped_duplicate', 'skipped_non_hero', 'error'
    custom_filename_stem TEXT,
    error_message TEXT,
    
    UNIQUE(drive_id, rel_path)
);

-- Add foreign key reference index on bursts hero_asset_id
CREATE INDEX IF NOT EXISTS idx_bursts_hero ON bursts(hero_asset_id);
CREATE INDEX IF NOT EXISTS idx_bursts_drive ON bursts(drive_id);

-- Asset Indexes
CREATE INDEX IF NOT EXISTS idx_assets_drive_status ON assets(drive_id, ingest_status);
CREATE INDEX IF NOT EXISTS idx_assets_drive_media ON assets(drive_id, media_type);
CREATE INDEX IF NOT EXISTS idx_assets_blake3 ON assets(blake3_hash);
CREATE INDEX IF NOT EXISTS idx_assets_group ON assets(group_id);
CREATE INDEX IF NOT EXISTS idx_assets_burst ON assets(burst_id);
CREATE INDEX IF NOT EXISTS idx_assets_status ON assets(ingest_status, omni_tag_status);
CREATE INDEX IF NOT EXISTS idx_assets_captured ON assets(captured_at_utc);
CREATE INDEX IF NOT EXISTS idx_assets_duplicate ON assets(is_duplicate_of_asset_id);

-- 5. Omni Tags Table (Phase 2 Liquid LFM3 Omni 2B)
CREATE TABLE IF NOT EXISTS omni_tags (
    asset_id INTEGER PRIMARY KEY REFERENCES assets(id) ON DELETE CASCADE,
    model_name TEXT,
    category TEXT,
    species_common TEXT,
    species_confidence REAL,
    behavior TEXT,
    lighting_mood TEXT,
    shot_framing TEXT,
    aesthetic_score REAL,
    reel_worthy INTEGER DEFAULT 0,
    visual_caption TEXT,
    suggested_filename TEXT,
    audio_summary TEXT,
    audio_events_json TEXT,
    speech_transcript TEXT,
    has_useful_ambient_audio INTEGER DEFAULT 0,
    raw_json TEXT,
    tagged_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_omni_tags_category ON omni_tags(category);
CREATE INDEX IF NOT EXISTS idx_omni_tags_score ON omni_tags(aesthetic_score);

-- 6. Video Segments Table (Phase 2 Video Highlights)
CREATE TABLE IF NOT EXISTS video_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    start_sec REAL NOT NULL,
    end_sec REAL NOT NULL,
    action_summary TEXT,
    audio_note TEXT,
    highlight_score REAL
);
CREATE INDEX IF NOT EXISTS idx_video_segments_asset ON video_segments(asset_id);

-- 7. Rename Journal Table (Phase 3 Safe Relocation & Rollback)
CREATE TABLE IF NOT EXISTS rename_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    mode TEXT NOT NULL, -- 'dry_run', 'copy', 'move'
    old_abs_path TEXT NOT NULL,
    new_abs_path TEXT NOT NULL,
    status TEXT NOT NULL, -- 'pending', 'success', 'rolled_back', 'failed'
    executed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_journal_run ON rename_journal(run_id);
CREATE INDEX IF NOT EXISTS idx_journal_asset ON rename_journal(asset_id);

-- 8. Full-Text Search (FTS5) Table
CREATE VIRTUAL TABLE IF NOT EXISTS assets_fts USING fts5(
    asset_id UNINDEXED,
    original_folder_hint,
    species_common,
    visual_caption,
    audio_summary,
    speech_transcript,
    tokenize = 'porter unicode61'
);
