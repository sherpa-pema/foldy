"""Fast BLAKE3 streaming hasher for exact media deduplication."""

from __future__ import annotations

from pathlib import Path
import blake3


def compute_blake3_hash(file_path: str | Path, chunk_size: int = 4 * 1024 * 1024) -> str:
    """
    Compute full BLAKE3 cryptographic hash of a file using chunked streaming (4 MB default).
    Low memory footprint even for multi-gigabyte RAW and 4K/8K video files.
    Returns 64-character lowercase hex string.
    """
    path = Path(file_path)
    hasher = blake3.blake3()

    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)

    return hasher.hexdigest()
