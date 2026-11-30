Chungba Wildlife Archive Organizer



A local, AI-powered wildlife photography archive organizer.



Chungba Wildlife Archive Organizer is a privacy-focused desktop application designed to organize, analyze, tag, and search large wildlife photography collections across multiple external HDDs and SSDs.



It supports RAW images, JPEGs, videos, and metadata sidecars, using local AI models for intelligent media understanding.



Key Features

Smart Ingestion: Recursive media scanning, drive identification, and RAW/JPEG/XMP grouping.

Duplicate Detection: BLAKE3 hashing and automatic duplicate identification.

Image Analysis: EXIF extraction, sharpness scoring, perceptual hashing, and burst detection.

AI Tagging: Local Liquid LFM3 Omni 2B multimodal processing for species, behavior, captions, and audio insights.

Video \& Audio: Automatic keyframe extraction and audio analysis.

Smart Search: SQLite FTS5-powered keyword and natural-language search.

Photography Studio UI: Minimalistic browser-based interface for scanning, tagging, browsing, and managing archives.

Local-First: No cloud dependency; media processing stays on the local machine.

Technology Stack

Python, FastAPI

SQLite, FTS5

Liquid LFM3 Omni 2B, llama.cpp

ExifTool

FFmpeg / FFprobe

Pillow, ImageHash, BLAKE3

Pydantic v2

Development Status

Phase	Description	Status

1	Foundation \& Read-Only Ingest	Completed

2	Multimodal AI Tagging \& Search	Completed

3	Local Photography Studio UI	Completed

4	Non-Destructive Organization \& Relocation	Planned

Getting Started



Requirements:



Windows 10/11

Python

NVIDIA GPU (GTX 1060 6GB target configuration)

ExifTool

FFmpeg / FFprobe

llama.cpp and LFM3 Omni 2B model files



Launch the application:



Double-click:



text

Launch\_Archive\_UI.bat





Or run:



bash

archive-org ui





Open in your browser:



text

http://127.0.0.1:8848



Data Safety

Phases 1, 2, and 3 are strictly non-destructive.

Original media files are never renamed, moved, edited, overwritten, or deleted.

All metadata is stored in a local SQLite database.

Temporary processing files are automatically cleaned up.

Tests use synthetic media in temporary directories.



Phase 4 will introduce controlled file organization with dry-run previews, journaled operations, and rollback support.



Project Philosophy



Your photography archive is irreplaceable. Your software should treat it that way.



Built to make large wildlife photography collections intelligent, searchable, organized, and safe.

