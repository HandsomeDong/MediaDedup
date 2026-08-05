from __future__ import annotations

import hashlib
from pathlib import Path

SAMPLE_SIZE = 1024 * 1024


def quick_signature(path: Path) -> bytes:
    """Hash file size plus at most 1 MiB from start, middle and end."""
    size = path.stat().st_size
    hasher = hashlib.blake2b(digest_size=20, person=b"MediaDedupQuick")
    hasher.update(size.to_bytes(8, "little", signed=False))
    offsets = sorted({0, max(0, size // 2 - SAMPLE_SIZE // 2), max(0, size - SAMPLE_SIZE)})
    with path.open("rb", buffering=0) as handle:
        for offset in offsets:
            handle.seek(offset)
            block = handle.read(SAMPLE_SIZE)
            hasher.update(offset.to_bytes(8, "little"))
            hasher.update(len(block).to_bytes(4, "little"))
            hasher.update(block)
    return hasher.digest()


def full_hash(path: Path, chunk_size: int = 4 * 1024 * 1024) -> bytes:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            hasher.update(chunk)
    return hasher.digest()

