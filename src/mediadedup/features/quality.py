from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from .image import ImageFeatures, load_normalized_image
from .video import VideoFeatures


def image_quality(path: Path, feature: ImageFeatures) -> dict[str, float | int | None]:
    rgb, width, height, _ = load_normalized_image(path, max_side=768)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    bytes_per_pixel = path.stat().st_size / max(1, width * height)
    compression_score = float(np.clip(bytes_per_pixel / 1.5, 0, 1))
    return {"sharpness": sharpness, "compression_score": compression_score,
            "black_border_ratio": feature.black_border_ratio, "watermark_score": 0.0,
            "is_corrupt": int(feature.is_corrupt)}


def video_quality(metadata: dict[str, object], feature: VideoFeatures) -> dict[str, float | int | None]:
    width, height = int(metadata["width"]), int(metadata["height"])
    fps = float(metadata.get("fps") or 24)
    bitrate = int(metadata.get("bitrate") or 0)
    bits_per_pixel_frame = bitrate / max(1.0, width * height * fps)
    reencode_score = float(np.clip(1.0 - bits_per_pixel_frame / 0.18, 0, 1))
    return {"sharpness": None, "compression_score": float(np.clip(bits_per_pixel_frame / 0.18, 0, 1)),
            "black_border_ratio": feature.black_border_ratio, "watermark_score": 0.0,
            "has_audio": int(feature.has_audio), "reencode_score": reencode_score, "is_corrupt": 0}
