from __future__ import annotations

import cv2
import numpy as np


def _bits_to_u64(bits: np.ndarray) -> int:
    value = 0
    for bit in bits.reshape(-1):
        value = (value << 1) | int(bool(bit))
    return value


def phash(gray: np.ndarray) -> int:
    resized = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(resized)[:8, :8]
    median = float(np.median(low.reshape(-1)[1:]))
    return _bits_to_u64(low > median)


def dhash(gray: np.ndarray) -> int:
    resized = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    return _bits_to_u64(resized[:, 1:] > resized[:, :-1])


def ahash(gray: np.ndarray) -> int:
    resized = cv2.resize(gray, (8, 8), interpolation=cv2.INTER_AREA)
    return _bits_to_u64(resized > resized.mean())


def hamming(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def u64_blob(value: int) -> bytes:
    return value.to_bytes(8, "big", signed=False)


def blob_u64(value: bytes) -> int:
    return int.from_bytes(value, "big", signed=False)


def hash_segments(value: int, segment_bits: int = 16) -> list[tuple[int, int]]:
    mask = (1 << segment_bits) - 1
    return [(index, (value >> (index * segment_bits)) & mask) for index in range(64 // segment_bits)]

