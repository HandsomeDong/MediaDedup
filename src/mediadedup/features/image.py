from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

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
    is_corrupt: bool = False
    feature_version: int = FEATURE_VERSION


_EXIF_ORIENTATION_TAG = 274
_EXIF_TRANSPOSE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def _orientation(image: Image.Image) -> int:
    try:
        return int(image.getexif().get(_EXIF_ORIENTATION_TAG, 1))
    except (AttributeError, TypeError, ValueError, SyntaxError):
        return 1


def _apply_orientation(image: Image.Image, orientation: int) -> Image.Image:
    method = _EXIF_TRANSPOSE.get(orientation)
    return image.transpose(method) if method is not None else image


def _normalized_rgb(image: Image.Image, max_side: int) -> tuple[np.ndarray, int, int]:
    width, height = image.size
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (127, 127, 127, 255))
        background.alpha_composite(rgba)
        image = background.convert("RGB")
    else:
        image = image.convert("RGB")
    image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return np.asarray(image, dtype=np.uint8), width, height


def decode_jpeg_bytes(raw: bytes, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """Decode JPEG bytes, repairing a missing EOI marker in memory if needed."""
    try:
        decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), flags)
    except cv2.error:
        decoded = None
    if decoded is not None or not raw.startswith(b"\xff\xd8") or raw.endswith(b"\xff\xd9"):
        return decoded
    repaired_raw = raw + b"\xff\xd9"
    try:
        return cv2.imdecode(np.frombuffer(repaired_raw, dtype=np.uint8), flags)
    except cv2.error:
        return None


def _load_normalized_image(path: Path, max_side: int) -> tuple[np.ndarray, int, int, bool, bool]:
    # Reading bytes first avoids narrow-path issues in native Windows codecs.
    with path.open("rb") as handle:
        raw = handle.read()
    try:
        with Image.open(io.BytesIO(raw)) as image:
            animated = bool(getattr(image, "is_animated", False))
            image.seek(0)
            image = _apply_orientation(image, _orientation(image))
            rgb, width, height = _normalized_rgb(image, max_side)
            return rgb, width, height, animated, False
    except OSError as exc:
        # Pillow deliberately rejects truncated JPEG streams. OpenCV can often
        # recover their complete scan data without weakening Pillow globally.
        if "truncated" not in str(exc).lower():
            raise
        flags = cv2.IMREAD_COLOR | getattr(cv2, "IMREAD_IGNORE_ORIENTATION", 0)
        bgr = decode_jpeg_bytes(raw, flags)
        if bgr is None:
            raise exc
        with Image.open(io.BytesIO(raw)) as metadata:
            orientation = _orientation(metadata)
        recovered = _apply_orientation(Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)), orientation)
        rgb, width, height = _normalized_rgb(recovered, max_side)
        return rgb, width, height, False, True


def load_normalized_image(path: Path, max_side: int = 512) -> tuple[np.ndarray, int, int, bool]:
    rgb, width, height, animated, _ = _load_normalized_image(path, max_side)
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
    rgb, width, height, animated, is_corrupt = _load_normalized_image(path, 512)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return ImageFeatures(phash(gray), dhash(gray), ahash(gray), width / max(height, 1),
                         _histogram(rgb), _border_flags(rgb), _black_border_ratio(rgb), width, height,
                         animated, is_corrupt)


def histogram_similarity(left: bytes, right: bytes) -> float:
    a = np.frombuffer(left, dtype="<u2").astype(np.float32)
    b = np.frombuffer(right, dtype="<u2").astype(np.float32)
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom else 0.0
