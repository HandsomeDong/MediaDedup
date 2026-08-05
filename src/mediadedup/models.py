from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class MediaType(str, Enum):
    IMAGE = "image"
    VIDEO = "video"
    ANIMATED = "animated"
    UNSUPPORTED = "unsupported"


class ScanControl(str, Enum):
    RUNNING = "running"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    SUSPENDED = "suspended"


@dataclass(slots=True)
class InventoryItem:
    path: Path
    normalized_path: str
    extension: str
    media_type: MediaType
    file_size: int = 0
    modified_time_ns: int = 0
    created_time_ns: int = 0
    device_or_volume_id: str | None = None
    file_identity: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    fps: float | None = None
    bitrate: int | None = None
    codec: str | None = None
    readable: bool = True
    error: str | None = None


@dataclass(slots=True)
class InventorySummary:
    image_count: int = 0
    image_bytes: int = 0
    video_count: int = 0
    video_bytes: int = 0
    animated_count: int = 0
    animated_bytes: int = 0
    unsupported_count: int = 0
    unreadable_count: int = 0
    estimated_feature_bytes: int = 0
    items: list[InventoryItem] = field(default_factory=list)

    def add(self, item: InventoryItem) -> None:
        self.items.append(item)
        if not item.readable:
            self.unreadable_count += 1
        if item.media_type is MediaType.IMAGE:
            self.image_count += 1
            self.image_bytes += item.file_size
            self.estimated_feature_bytes += 320
        elif item.media_type is MediaType.VIDEO:
            self.video_count += 1
            self.video_bytes += item.file_size
            self.estimated_feature_bytes += 128 * 39 + 3000
        elif item.media_type is MediaType.ANIMATED:
            self.animated_count += 1
            self.animated_bytes += item.file_size
            self.estimated_feature_bytes += 384
        else:
            self.unsupported_count += 1


@dataclass(slots=True)
class MatchResult:
    left_id: int
    right_id: int
    level: str
    score: float
    duplicate_type: str
    evidence: str
    left_range_ms: tuple[int, int] | None = None
    right_range_ms: tuple[int, int] | None = None
    coverage_ratio: float | None = None
    time_scale_ratio: float | None = None
    average_frame_similarity: float | None = None
    local_inlier_count: int | None = None
    local_inlier_ratio: float | None = None
    overlap_ratio: float | None = None
    recommendation_media_id: int | None = None
    recommendation_reason: str | None = None
