# Lessons Learned

## llama-server CUDA & GPU Offload
- **Trigger / Context:** Launching local GGUF models on NVIDIA GPU (GTX 1060 6GB) on Windows.
- **What went wrong:** Hardcoding an unsloth build of llama-server that lacked CUDA 12 runtime DLLs in its directory or PATH caused `llama-server.exe --list-devices` to report no devices. The server silently ignored `-ngl 99` and ran 100% on CPU while returning 200 OK on health endpoints.
- **Rule to follow:** Always verify GPU device detection (`--list-devices`) and pass the directory containing the CUDA runtime DLLs (`C:\tools\llama.cpp`) directly in the child process `PATH`. Expose the active compute device (`CUDA0` vs CPU) explicitly in status APIs so silent fallback never goes unnoticed.

## Python Dataclass Field Ordering
- **Trigger / Context:** Adding optional or defaulted fields to existing dataclasses (such as `DiscoveredFile`).
- **What went wrong:** Adding `file_created_at_utc: Optional[str] = None` before non-default fields like `original_folder_hint: str` raised `TypeError: non-default argument follows default argument`.
- **Rule to follow:** In Python `@dataclass`, always position all fields with default values at the end of the class definition after all mandatory/non-default attributes.

## Drive Volume Serial Numbers vs. Directory Identity
- **Trigger / Context:** Multi-folder scans across the same Windows disk partition (e.g. `C:` or `D:`).
- **What went wrong:** Looking up drives by hardware volume serial number caused distinct subdirectories on the same volume to be treated as the same drive. This clobbered `mount_point_last` and merged previously scanned files with newly scanned files in the Studio UI table.
- **Rule to follow:** Volume serial numbers identify physical disk partitions, not individual directory trees. Only match by volume serial for filesystem partition roots (e.g., `E:\` moved to `F:\`). For directory-level scans, treat distinct directory paths and user-assigned labels as unique source identities and avoid falling back to the previous drive when an unscanned path is requested.

## Workspace State on Initial Application Launch
- **Trigger / Context:** Launching or refreshing the Studio UI before a folder or drive is selected.
- **What went wrong:** Hardcoding a default drive label (`value="DRIVE_01"`) in HTML inputs and calling `loadWorkspaceFiles()` during page `init()` caused the Scanned Directory Files panel to automatically fetch and render files from older processed folders on a fresh launch.
- **Rule to follow:** Never query or unhide workspace-scoped file tables during application initialization when no directory is selected. Start input fields empty, keep the workspace file table hidden on launch, and strictly gate file queries until the user explicitly selects or scans a target directory.
