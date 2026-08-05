from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .hashing import ahash, dhash, phash

FEATURE_VERSION = 1


@dataclass(slots=True)
class ImageFeatures:
    phash: int
    dhash: int
    ahash: int
    aspect_ratio: float
    color_histogram: bytes
    border_flags: int
    black_border_ratio: float
    width: int
    height: int
    animated: bool
    feature_version: int = FEATURE_VERSION


def load_normalized_image(path: Path, max_side: int = 512) -> tuple[np.ndarray, int, int, bool]:
    # Reading bytes first avoids narrow-path issues in native Windows codecs.
    with path.open("rb") as handle:
        raw = handle.read()
    with Image.open(io.BytesIO(raw)) as image:
        animated = bool(getattr(image, "is_animated", False))
        image.seek(0)
        image = ImageOps.exif_transpose(image)
        width, height = image.size
        if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
            rgba = image.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (127, 127, 127, 255))
            background.alpha_composite(rgba)
            image = background.convert("RGB")
        else:
            image = image.convert("RGB")
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        rgb = np.asarray(image, dtype=np.uint8)
    return rgb, width, height, animated


def _histogram(rgb: np.ndarray) -> bytes:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 4], [0, 180, 0, 256]).reshape(-1)
    total = float(hist.sum()) or 1.0
    quantized = np.clip(np.rint(hist / total * 65535), 0, 65535).astype("<u2")
    return quantized.tobytes()


def _border_flags(rgb: np.ndarray) -> int:
    height, width = rgb.shape[:2]
    band = max(1, min(width, height) // 40)
    border = np.concatenate((rgb[:band].reshape(-1, 3), rgb[-band:].reshape(-1, 3),
                             rgb[:, :band].reshape(-1, 3), rgb[:, -band:].reshape(-1, 3)))
    mean = float(border.mean())
    variance = float(border.var())
    return (1 if mean < 12 and variance < 80 else 0) | (2 if mean > 243 and variance < 80 else 0)


def _black_border_ratio(rgb: np.ndarray) -> float:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    band_y, band_x = max(1, height // 8), max(1, width // 8)
    edge_mask = np.zeros_like(gray, dtype=bool)
    edge_mask[:band_y] = True; edge_mask[-band_y:] = True
    edge_mask[:, :band_x] = True; edge_mask[:, -band_x:] = True
    return float(((gray < 14) & edge_mask).sum() / max(1, gray.size))


def extract_image_features(path: Path) -> ImageFeatures:
    rgb, width, height, animated = load_normalized_image(path)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return ImageFeatures(phash(gray), dhash(gray), ahash(gray), width / max(height, 1),
                         _histogram(rgb), _border_flags(rgb), _black_border_ratio(rgb), width, height, animated)


def histogram_similarity(left: bytes, right: bytes) -> float:
    a = np.frombuffer(left, dtype="<u2").astype(np.float32)
    b = np.frombuffer(right, dtype="<u2").astype(np.float32)
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom else 0.0
