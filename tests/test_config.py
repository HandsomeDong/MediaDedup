from __future__ import annotations

from pathlib import Path

from mediadedup.config import AppConfig, app_data_dir


def test_config_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "配置.toml"
    config = AppConfig(); config.scan.image_workers = 7; config.matching.full_hash_small_mb = 12
    config.matching.scene_threshold = 0.41; config.matching.display_similarity_threshold = 0.73
    config.matching.compare_same_directory_files = True
    config.storage.media_browse_roots = [str(tmp_path / "媒体一"), str(tmp_path / "媒体 二")]
    config.storage.incremental_browse_roots = [str(tmp_path / "待查重")]
    config.storage.windows_path_mappings = {
        str(tmp_path / "媒体一"): r"\\192.168.1.20\Media"
    }
    config.thumbnail.cache_dir = tmp_path / "缩略图 cache"; config.quarantine.directory = tmp_path / "隔离区"; config.save(path)
    loaded = AppConfig.load(path)
    assert loaded.scan.image_workers == 7
    assert loaded.matching.full_hash_small_mb == 12
    assert loaded.thumbnail.cache_dir == config.thumbnail.cache_dir
    assert loaded.quarantine.directory == config.quarantine.directory
    assert loaded.matching.scene_threshold == 0.41
    assert loaded.matching.display_similarity_threshold == 0.73
    assert loaded.matching.compare_same_directory_files is True
    assert loaded.storage.media_browse_roots == config.storage.media_browse_roots
    assert loaded.storage.incremental_browse_roots == config.storage.incremental_browse_roots
    assert loaded.storage.windows_path_mappings == config.storage.windows_path_mappings
    assert loaded.matching.image_matching_profile == "balanced"
    assert loaded.matching.image_candidate_limit == 60
    assert loaded.matching.image_local_candidate_limit == 20
    assert loaded.matching.image_bucket_segment_radius == 1
    assert loaded.matching.local_min_hull_ratio == 0.025
    assert loaded.matching.local_min_axis_span == 0.20
    assert loaded.matching.local_min_grid_cells == 3
    assert loaded.matching.local_min_content_similarity == 0.50
    assert loaded.matching.video_sampling_profile == "extreme"
    assert loaded.matching.video_max_frames == 24
    assert loaded.matching.scene_change_enabled is False


def test_legacy_storage_mode_is_ignored_and_not_written_back(tmp_path: Path) -> None:
    path = tmp_path / "legacy.toml"
    path.write_text('[storage]\nmedia_location_mode = "nas"\nmedia_browse_roots = ["D:/Media"]\n',
                    encoding="utf-8")
    config = AppConfig.load(path)
    assert config.storage.media_browse_roots == ["D:/Media"]
    config.save(path)
    assert "media_location_mode" not in path.read_text(encoding="utf-8")


def test_same_directory_matching_is_disabled_by_default() -> None:
    assert AppConfig().matching.compare_same_directory_files is False


def test_legacy_config_is_forced_to_confirmed_extreme_sampling(tmp_path: Path) -> None:
    path = tmp_path / "旧配置.toml"
    path.write_text("[matching]\nvideo_max_frames = 128\nscene_max_candidates = 64\n", encoding="utf-8")
    loaded = AppConfig.load(path)
    assert loaded.matching.video_max_frames == 24
    assert loaded.matching.scene_max_candidates == 0
    assert loaded.matching.scene_change_enabled is False


def test_portable_data_directory_environment(tmp_path: Path, monkeypatch) -> None:
    portable = tmp_path / "便携 数据"
    monkeypatch.setenv("MEDIADEDUP_DATA_DIR", str(portable))
    assert app_data_dir() == portable.resolve()
