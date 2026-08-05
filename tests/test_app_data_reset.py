from __future__ import annotations

from pathlib import Path

import pytest

from mediadedup.config import AppConfig
from mediadedup.db import Database
from mediadedup.services.app_data_reset import AppDataResetService


def make_reset_config(data: Path) -> AppConfig:
    config = AppConfig()
    config.database_path = data / "mediadedup.db"
    config.thumbnail.cache_dir = data / "thumbnails"
    config.quarantine.directory = data / "quarantine"
    return config


def test_clear_all_generated_data_keeps_original_media(tmp_path: Path) -> None:
    data = tmp_path / "应用数据"; data.mkdir()
    config = make_reset_config(data)
    database = Database(config.database_path); database.migrate(); database.close()
    config.thumbnail.cache_dir.mkdir(); (config.thumbnail.cache_dir / "thumb.jpg").write_bytes(b"thumb")
    logs = data / "logs"; logs.mkdir(); (logs / "app.log").write_text("log", encoding="utf-8")
    config.quarantine.directory.mkdir()
    config.save(data / "config.toml")
    original = tmp_path / "用户收藏.jpg"; original.write_bytes(b"media")
    summary = AppDataResetService(config, data).clear_all()
    assert summary.removed_files >= 2 and summary.removed_directories == 3
    assert original.read_bytes() == b"media"
    assert not config.database_path.exists()
    assert not Path(str(config.database_path) + "-wal").exists()
    assert not (data / "config.toml").exists()
    assert not config.thumbnail.cache_dir.exists() and not logs.exists()


def test_clear_all_is_blocked_when_quarantine_contains_user_file(tmp_path: Path) -> None:
    data = tmp_path / "data"; data.mkdir()
    config = make_reset_config(data); config.quarantine.directory.mkdir()
    quarantined = config.quarantine.directory / "待恢复.jpg"; quarantined.write_bytes(b"user media")
    config.database_path.write_bytes(b"database")
    service = AppDataResetService(config, data)
    with pytest.raises(RuntimeError, match="隔离区仍有文件"):
        service.clear_all()
    assert quarantined.exists() and config.database_path.exists()


def test_clear_all_rejects_generated_directory_outside_data_root(tmp_path: Path) -> None:
    data = tmp_path / "data"; data.mkdir()
    outside = tmp_path / "outside"; outside.mkdir()
    config = make_reset_config(data); config.thumbnail.cache_dir = outside
    with pytest.raises(RuntimeError, match="不安全的数据目录"):
        AppDataResetService(config, data).ensure_can_clear()
    assert outside.exists()
