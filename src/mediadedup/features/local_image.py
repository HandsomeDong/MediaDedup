from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from mediadedup.config import MatchingConfig


@dataclass(slots=True)
class LocalVerification:
    verified: bool
    keypoints_left: int
    keypoints_right: int
    ratio_matches: int
    inlier_count: int
    inlier_ratio: float
    effective_match_ratio: float
    overlap_ratio: float
    left_overlap_ratio: float
    right_overlap_ratio: float
    watermark_score: float
    rotation_degrees: float
    transform_type: str
    left_inlier_hull_ratio: float = 0.0
    right_inlier_hull_ratio: float = 0.0
    left_grid_cells: int = 0
    right_grid_cells: int = 0
    content_similarity: float = 0.0


@dataclass(slots=True)
class PreparedLocalImage:
    """Disposable decoded image and ORB data reused within one candidate batch."""

    gray: np.ndarray
    keypoints: list[cv2.KeyPoint]
    descriptors: np.ndarray | None


def _gray(path: Path, max_side: int = 1400) -> np.ndarray:
    with path.open("rb") as handle:
        raw = handle.read()
    with Image.open(io.BytesIO(raw)) as image:
        image = ImageOps.exif_transpose(image).convert("L")
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        return np.asarray(image, dtype=np.uint8)


def _empty(left: int = 0, right: int = 0, matches: int = 0) -> LocalVerification:
    return LocalVerification(False, left, right, matches, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "insufficient_features")


def _spatial_support(points: np.ndarray, width: int, height: int) -> tuple[float, float, float, int, bool]:
    flat = points.reshape(-1, 2)
    if len(flat) < 3:
        return 0.0, 0.0, 0.0, 0, False
    hull = cv2.convexHull(flat.astype(np.float32))
    hull_ratio = abs(float(cv2.contourArea(hull))) / max(1.0, float(width * height))
    x_span = float(np.ptp(flat[:, 0])) / max(1, width)
    y_span = float(np.ptp(flat[:, 1])) / max(1, height)
    grid_x = np.clip((flat[:, 0] / max(1, width) * 4).astype(int), 0, 3)
    grid_y = np.clip((flat[:, 1] / max(1, height) * 4).astype(int), 0, 3)
    grid_cells = len(set(zip(grid_x.tolist(), grid_y.tolist())))
    center_x = float(np.mean(flat[:, 0])) / max(1, width)
    center_y = float(np.mean(flat[:, 1])) / max(1, height)
    near_corner = (center_x < 0.27 or center_x > 0.73) and (center_y < 0.27 or center_y > 0.73)
    return hull_ratio, x_span, y_span, grid_cells, near_corner


def _correlation(left: np.ndarray, right: np.ndarray, valid: np.ndarray, fallback: float) -> float:
    left_values = left[valid].astype(np.float32)
    right_values = right[valid].astype(np.float32)
    if left_values.size < 64 or float(left_values.std()) < 2.0 or float(right_values.std()) < 2.0:
        return fallback
    value = float(np.corrcoef(left_values, right_values)[0, 1])
    return float(np.clip(value if np.isfinite(value) else 0.0, 0.0, 1.0))


def _content_similarity(warped: np.ndarray, target: np.ndarray, valid: np.ndarray,
                        max_side: int = 320) -> float:
    height, width = target.shape
    scale = min(1.0, max_side / max(height, width, 1))
    if scale < 1.0:
        size = (max(1, int(width * scale)), max(1, int(height * scale)))
        warped = cv2.resize(warped, size, interpolation=cv2.INTER_AREA)
        target = cv2.resize(target, size, interpolation=cv2.INTER_AREA)
        valid = cv2.resize(valid.astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
    valid = cv2.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1) > 0
    if int(valid.sum()) < 64:
        return 0.0
    left_blur = cv2.GaussianBlur(warped, (3, 3), 0)
    right_blur = cv2.GaussianBlur(target, (3, 3), 0)
    luma_similarity = 1.0 - float(cv2.absdiff(left_blur, right_blur)[valid].mean()) / 255.0
    gray_correlation = _correlation(left_blur, right_blur, valid, luma_similarity)
    left_edge = cv2.magnitude(cv2.Sobel(left_blur, cv2.CV_32F, 1, 0),
                              cv2.Sobel(left_blur, cv2.CV_32F, 0, 1))
    right_edge = cv2.magnitude(cv2.Sobel(right_blur, cv2.CV_32F, 1, 0),
                               cv2.Sobel(right_blur, cv2.CV_32F, 0, 1))
    edge_correlation = _correlation(left_edge, right_edge, valid, luma_similarity)
    return float(np.clip(gray_correlation * 0.60 + edge_correlation * 0.40, 0.0, 1.0))


def prepare_local_features(path: Path, config: MatchingConfig) -> PreparedLocalImage:
    gray = _gray(path)
    orb = cv2.ORB_create(nfeatures=config.local_max_features, scaleFactor=1.2, nlevels=8,
                         edgeThreshold=21, fastThreshold=10)
    points, descriptors = orb.detectAndCompute(gray, None)
    return PreparedLocalImage(gray, points, descriptors)


def verify_prepared_local_features(left: PreparedLocalImage, right: PreparedLocalImage,
                                   config: MatchingConfig) -> LocalVerification:
    """Match two temporary preparations without decoding the current image again."""
    left_points, left_desc = left.keypoints, left.descriptors
    right_points, right_desc = right.keypoints, right.descriptors
    if left_desc is None or right_desc is None:
        return _empty(len(left_points), len(right_points))
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    pairs = matcher.knnMatch(left_desc, right_desc, k=2)
    good = [first for pair in pairs if len(pair) == 2 for first, second in [pair]
            if first.distance < config.local_ratio_test * second.distance]
    if len(good) < config.local_min_matches:
        return _empty(len(left_points), len(right_points), len(good))
    source = np.float32([left_points[match.queryIdx].pt for match in good]).reshape(-1, 1, 2)
    destination = np.float32([right_points[match.trainIdx].pt for match in good]).reshape(-1, 1, 2)
    homography, mask = cv2.findHomography(source, destination, cv2.RANSAC, 4.0, maxIters=2000, confidence=0.995)
    if homography is None or mask is None:
        return _empty(len(left_points), len(right_points), len(good))
    inliers = int(mask.ravel().sum())
    inlier_ratio = inliers / len(good)
    effective_ratio = inliers / max(1, min(len(left_points), len(right_points)))
    left_height, left_width = left.gray.shape
    right_height, right_width = right.gray.shape
    inlier_mask = mask.ravel().astype(bool)
    source_support = _spatial_support(source[inlier_mask], left_width, left_height)
    destination_support = _spatial_support(destination[inlier_mask], right_width, right_height)
    spatially_distributed = (
        source_support[0] >= config.local_min_hull_ratio
        and destination_support[0] >= config.local_min_hull_ratio
        and source_support[1] >= config.local_min_axis_span
        and destination_support[1] >= config.local_min_axis_span
        and source_support[2] >= config.local_min_axis_span
        and destination_support[2] >= config.local_min_axis_span
        and source_support[3] >= config.local_min_grid_cells
        and destination_support[3] >= config.local_min_grid_cells
    )
    if not spatially_distributed:
        transform = "shared_corner_overlay" if source_support[4] and destination_support[4] else "localized_match_only"
        return LocalVerification(False, len(left_points), len(right_points), len(good), inliers,
                                 inlier_ratio, effective_ratio, 0.0, 0.0, 0.0, 0.0, 0.0, transform,
                                 source_support[0], destination_support[0], source_support[3],
                                 destination_support[3], 0.0)
    corners = np.float32([[[0, 0]], [[left_width, 0]], [[left_width, left_height]], [[0, left_height]]])
    transformed = cv2.perspectiveTransform(corners, homography).reshape(-1, 2).astype(np.float32)
    target = np.float32([[0, 0], [right_width, 0], [right_width, right_height], [0, right_height]])
    transformed = cv2.convexHull(transformed).reshape(-1, 2)
    intersection, _ = cv2.intersectConvexConvex(transformed, target)
    transformed_area = max(1.0, abs(float(cv2.contourArea(transformed))))
    target_area = float(right_width * right_height)
    left_overlap = float(np.clip(intersection / transformed_area, 0, 1))
    right_overlap = float(np.clip(intersection / target_area, 0, 1))
    overlap = min(left_overlap, right_overlap)
    rotation = math.degrees(math.atan2(float(homography[1, 0]), float(homography[0, 0])))
    warped = cv2.warpPerspective(left.gray, homography, (right_width, right_height))
    valid = cv2.warpPerspective(np.full_like(left.gray, 255), homography, (right_width, right_height)) > 0
    difference = cv2.absdiff(warped, right.gray)
    changed = (difference > 32) & valid
    watermark_score = float(changed.sum() / max(1, valid.sum()))
    content_similarity = _content_similarity(warped, right.gray, valid)
    verified = (inliers >= config.local_min_inliers and inlier_ratio >= config.local_min_inlier_ratio
                and overlap >= config.local_min_overlap_ratio
                and content_similarity >= config.local_min_content_similarity)
    if abs(rotation) >= 2.0:
        transform = "rotation"
    elif overlap < 0.90:
        transform = "crop_or_border"
    elif 0.008 <= watermark_score <= 0.28:
        transform = "watermark_or_local_edit"
    else:
        transform = "local_transform"
    # Descriptors and keypoints are intentionally not returned or persisted.
    return LocalVerification(verified, len(left_points), len(right_points), len(good), inliers,
                             inlier_ratio, effective_ratio, overlap, left_overlap, right_overlap,
                             watermark_score, rotation, transform, source_support[0], destination_support[0],
                             source_support[3], destination_support[3], content_similarity)


def verify_local_features(left_path: Path, right_path: Path, config: MatchingConfig) -> LocalVerification:
    """Compute disposable ORB descriptors only for an already recalled candidate pair."""
    left = prepare_local_features(left_path, config)
    right = prepare_local_features(right_path, config)
    return verify_prepared_local_features(left, right, config)
