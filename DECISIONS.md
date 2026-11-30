# Architecture Decision Records (ADRs)

## ADR-001: Standalone llama.cpp Inference Engine with CUDA 12 Offload
- **Status:** Accepted
- **Context:** The local multimodal LLM (`Liquid LFM3 Omni 2B`) was previously falling back to CPU execution because the child process runner invoked an Unsloth binary lacking CUDA 12 runtime DLLs.
- **Decision:** 
  1. Point `omni.server_bin` directly to the machine's standalone `llama.cpp` installation at `C:\tools\llama.cpp\llama-server.exe`.
  2. Inject `C:\tools\llama.cpp` into the subprocess execution `PATH` so `cublas64_12.dll`, `cudart64_12.dll`, and `ggml-cuda.dll` load properly.
  3. Configure `-ngl 99` (full GPU offload) and `-c 4096` (context window) to guarantee the 4.2 GB model fits within the 6 GB VRAM of the NVIDIA GeForce GTX 1060.
  4. Expose the active compute device (`CUDA0: NVIDIA GeForce GTX 1060 6GB`) directly on engine status APIs and UI header.
- **Consequences:** 100% GPU offloading with 0% CPU model bottlenecks and zero dependency on Unsloth or LM Studio backends.

## ADR-002: Descriptive-Only AI Filenames and Non-Destructive Workspace Panel
- **Status:** Accepted
- **Context:** The user requested listing scanned files in a separate Studio UI table with file names, sizes, creation dates, metadata, EXIF, and blank columns for "New File Name" and "Description" until the LLM analyzes them. Filenames must follow a descriptive-only convention without breaking existing archive functionality.
- **Decision:**
  1. Strictly non-destructive: Source files on disk are never renamed, moved, or modified during read-only scan or tagging.
  2. LFM3 Omni 2B prompt and schema updated with `suggested_filename` producing concise descriptive stems in lowercase `snake_case` (e.g. `snow_leopard_stalking_ridge.jpg`).
  3. Built `GET /api/workspace/files` returning complete metadata and EXIF summaries along with AI-generated names and descriptions.
  4. Built a responsive dark-themed Scanned Directory Files table on the Workspace view that populates on scan and live-updates in-place via SSE as each asset is analyzed.

## ADR-003: Distinct Folder Source Identity & Workspace File Scoping
- **Status:** Accepted
- **Context:** In the Studio UI, scanning a new directory on the same Windows partition was recycling the previous drive entry (due to identical volume serial numbers) and merging files from previous directories into the Scanned Directory Files table.
- **Decision:**
  1. Path-first source identity: In `_resolve_drive_metadata` and `register_or_get_drive`, distinguish directory paths so each distinct folder receives its own unique drive record and label (`DRIVE_01`, `DRIVE_02`, etc.) even when sharing the same partition.
  2. Volume serial matching is restricted strictly to partition roots (e.g. `E:\` remounting as `F:\`) and never allowed to hijack distinct subdirectory paths.
  3. Strict scoping in `/api/workspace/files`: When `folder_path` or `drive_label` is queried, return only records matching that target. Remove unrequested fallback to previous drives for unscanned folders, returning a clean 0-file empty state instead.
- **Consequences:** Scanned directories remain strictly isolated; previous directory files no longer contaminate new directory views, and file paths on disk remain accurate for thumbnails, previews, and AI tagging.
