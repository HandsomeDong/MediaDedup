from __future__ import annotations

import os
import sys
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def app_data_dir() -> Path:
    override = os.environ.get("MEDIADEDUP_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    executable_dir = Path(sys.executable).resolve().parent
    source_root = Path(__file__).resolve().parents[2]
    for candidate in (executable_dir, source_root):
        if (candidate / "portable.flag").exists():
            return candidate / "data"
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "MediaDedup" if base else Path.home() / ".mediadedup"


@dataclass(slots=True)
class ScanConfig:
    image_workers: int = 4
    video_workers: int = 1
    batch_size: int = 32
    follow_symlinks: bool = False


@dataclass(slots=True)
class StorageConfig:
    probe_timeout_seconds: float = 5.0
    initial_retry_seconds: float = 2.0
    max_retry_seconds: float = 60.0
    max_wait_seconds: float = 1800.0
    media_browse_roots: list[str] = field(default_factory=list)
    incremental_browse_roots: list[str] = field(default_factory=list)
    windows_path_mappings: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class MatchingConfig:
    image_candidate_limit: int = 60
    image_local_candidate_limit: int = 20
    image_matching_profile: str = "balanced"
    image_same_source_score: float = 0.86
    image_possible_edit_score: float = 0.68
    image_visually_similar_score: float = 0.52
    phash_same_source_distance: int = 10
    video_candidate_limit: int = 40
    video_frame_distance: int = 12
    video_min_sequence_ratio: float = 0.55
    video_max_frames: int = 24
    video_sampling_profile: str = "extreme"
    scene_change_enabled: bool = False
    full_hash_small_mb: int = 64
    local_feature_enabled: bool = True
    local_max_features: int = 1600
    local_ratio_test: float = 0.75
    local_min_matches: int = 12
    local_min_inliers: int = 8
    local_min_inlier_ratio: float = 0.35
    local_min_overlap_ratio: float = 0.22
    local_min_hull_ratio: float = 0.025
    local_min_axis_span: float = 0.20
    local_min_grid_cells: int = 3
    local_min_content_similarity: float = 0.50
    image_bucket_segment_radius: int = 1
    scene_threshold: float = 0.32
    scene_max_candidates: int = 0
    video_alignment_max_cells: int = 20_000
    video_speed_min: float = 0.88
    video_speed_max: float = 1.12
    display_similarity_threshold: float = 0.80
    compare_same_directory_files: bool = False


@dataclass(slots=True)
class PrivacyConfig:
    blur_previews: bool = True
    hide_paths_in_logs: bool = False
    clear_thumbnails_on_exit: bool = False


@dataclass(slots=True)
class ThumbnailConfig:
    cache_dir: Path = field(default_factory=lambda: app_data_dir() / "thumbnails")
    max_size_mb: int = 512


@dataclass(slots=True)
class QuarantineConfig:
    directory: Path = field(default_factory=lambda: app_data_dir() / "quarantine")


@dataclass(slots=True)
class AppConfig:
    database_path: Path = field(default_factory=lambda: app_data_dir() / "mediadedup.db")
    scan: ScanConfig = field(default_factory=ScanConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    thumbnail: ThumbnailConfig = field(default_factory=ThumbnailConfig)
    quarantine: QuarantineConfig = field(default_factory=QuarantineConfig)

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        config = cls()
        path = path or app_data_dir() / "config.toml"
        if not path.exists():
            return config
        with path.open("rb") as handle:
            raw: dict[str, Any] = tomllib.load(handle)
        db = raw.get("database", {})
        if db.get("path"):
            config.database_path = Path(db["path"]).expanduser()
        for section, obj in (("scan", config.scan), ("storage", config.storage),
                             ("matching", config.matching), ("privacy", config.privacy)):
            for key, value in raw.get(section, {}).items():
                if hasattr(obj, key):
                    setattr(obj, key, value)
        # Configurations written before the extreme profile existed must not silently keep 128-frame sampling.
        matching_raw = raw.get("matching", {})
        if "video_sampling_profile" not in matching_raw:
            config.matching.video_sampling_profile = "extreme"
            config.matching.video_max_frames = 24
            config.matching.scene_change_enabled = False
            config.matching.scene_max_candidates = 0
        # Older configurations used a very broad 300-candidate/radius-2 search.
        # Adopt the confirmed balanced profile once, while preserving explicit
        # values in all configurations written with a profile marker.
        if "image_matching_profile" not in matching_raw:
            config.matching.image_matching_profile = "balanced"
            config.matching.image_candidate_limit = 60
            config.matching.image_local_candidate_limit = 20
            config.matching.image_bucket_segment_radius = 1
        thumb = raw.get("thumbnail", {})
        if thumb.get("cache_dir"):
            config.thumbnail.cache_dir = Path(thumb["cache_dir"]).expanduser()
        if "max_size_mb" in thumb:
            config.thumbnail.max_size_mb = int(thumb["max_size_mb"])
        quarantine = raw.get("quarantine", {})
        if quarantine.get("directory"):
            config.quarantine.directory = Path(quarantine["directory"]).expanduser()
        return config

    def save(self, path: Path | None = None) -> Path:
        path = path or app_data_dir() / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        def boolean(value: bool) -> str:
            return "true" if value else "false"
        mapping_lines = "\n".join(
            f"{json.dumps(server_root, ensure_ascii=False)} = {json.dumps(client_root, ensure_ascii=False)}"
            for server_root, client_root in self.storage.windows_path_mappings.items()
        )
        text = f'''[database]
path = "{self.database_path.as_posix()}"

[scan]
image_workers = {self.scan.image_workers}
video_workers = {self.scan.video_workers}
batch_size = {self.scan.batch_size}
follow_symlinks = {boolean(self.scan.follow_symlinks)}

[storage]
probe_timeout_seconds = {self.storage.probe_timeout_seconds}
initial_retry_seconds = {self.storage.initial_retry_seconds}
max_retry_seconds = {self.storage.max_retry_seconds}
max_wait_seconds = {self.storage.max_wait_seconds}
media_browse_roots = {json.dumps(self.storage.media_browse_roots, ensure_ascii=False)}
incremental_browse_roots = {json.dumps(self.storage.incremental_browse_roots, ensure_ascii=False)}

[storage.windows_path_mappings]
{mapping_lines}

[matching]
image_candidate_limit = {self.matching.image_candidate_limit}
image_local_candidate_limit = {self.matching.image_local_candidate_limit}
image_matching_profile = "{self.matching.image_matching_profile}"
image_same_source_score = {self.matching.image_same_source_score}
image_possible_edit_score = {self.matching.image_possible_edit_score}
image_visually_similar_score = {self.matching.image_visually_similar_score}
phash_same_source_distance = {self.matching.phash_same_source_distance}
video_candidate_limit = {self.matching.video_candidate_limit}
video_frame_distance = {self.matching.video_frame_distance}
video_min_sequence_ratio = {self.matching.video_min_sequence_ratio}
video_max_frames = {self.matching.video_max_frames}
video_sampling_profile = "{self.matching.video_sampling_profile}"
scene_change_enabled = {boolean(self.matching.scene_change_enabled)}
full_hash_small_mb = {self.matching.full_hash_small_mb}
local_feature_enabled = {boolean(self.matching.local_feature_enabled)}
local_max_features = {self.matching.local_max_features}
local_ratio_test = {self.matching.local_ratio_test}
local_min_matches = {self.matching.local_min_matches}
local_min_inliers = {self.matching.local_min_inliers}
local_min_inlier_ratio = {self.matching.local_min_inlier_ratio}
local_min_overlap_ratio = {self.matching.local_min_overlap_ratio}
local_min_hull_ratio = {self.matching.local_min_hull_ratio}
local_min_axis_span = {self.matching.local_min_axis_span}
local_min_grid_cells = {self.matching.local_min_grid_cells}
local_min_content_similarity = {self.matching.local_min_content_similarity}
image_bucket_segment_radius = {self.matching.image_bucket_segment_radius}
scene_threshold = {self.matching.scene_threshold}
scene_max_candidates = {self.matching.scene_max_candidates}
video_alignment_max_cells = {self.matching.video_alignment_max_cells}
video_speed_min = {self.matching.video_speed_min}
video_speed_max = {self.matching.video_speed_max}
display_similarity_threshold = {self.matching.display_similarity_threshold}
compare_same_directory_files = {boolean(self.matching.compare_same_directory_files)}

[privacy]
blur_previews = {boolean(self.privacy.blur_previews)}
hide_paths_in_logs = {boolean(self.privacy.hide_paths_in_logs)}
clear_thumbnails_on_exit = {boolean(self.privacy.clear_thumbnails_on_exit)}

[thumbnail]
cache_dir = "{self.thumbnail.cache_dir.as_posix()}"
max_size_mb = {self.thumbnail.max_size_mb}

[quarantine]
directory = "{self.quarantine.directory.as_posix()}"
'''
        path.write_text(text, encoding="utf-8")
        return path
