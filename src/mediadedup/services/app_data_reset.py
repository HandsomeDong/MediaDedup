from __future__ import annotations

import shutil
import gc
import time
from dataclasses import dataclass
from pathlib import Path

from mediadedup.config import AppConfig, app_data_dir


@dataclass(frozen=True, slots=True)
class ResetSummary:
    removed_files: int
    removed_directories: int


class AppDataResetService:
    """Permanently remove generated application data, never user media or live quarantine files."""

    def __init__(self, config: AppConfig, data_directory: Path | None = None) -> None:
        self.config = config
        self.data_directory = (data_directory or app_data_dir()).resolve()

    def ensure_can_clear(self) -> None:
        quarantine = self.config.quarantine.directory.resolve()
        if quarantine.exists() and any(path.is_file() for path in quarantine.rglob("*")):
            raise RuntimeError("隔离区仍有文件。请先在“隔离区”页面恢复所有文件，再清除应用数据。")
        for directory in (self.config.thumbnail.cache_dir, self.data_directory / "logs",
                          self.config.quarantine.directory):
            self._validate_generated_directory(directory)

    def clear_all(self) -> ResetSummary:
        self.ensure_can_clear()
        gc.collect()  # Release sqlite connection objects whose context managers committed but did not close.
        removed_files = removed_directories = 0
        database = self.config.database_path.resolve()
        files = [database, Path(str(database) + "-wal"), Path(str(database) + "-shm"),
                 self.data_directory / "config.toml"]
        for path in files:
            if path.is_file():
                self._unlink_with_retry(path)
                removed_files += 1
        for directory in (self.config.thumbnail.cache_dir, self.data_directory / "logs",
                          self.config.quarantine.directory):
            resolved = directory.resolve()
            if resolved.exists():
                shutil.rmtree(resolved)
                removed_directories += 1
        return ResetSummary(removed_files, removed_directories)

    @staticmethod
    def _unlink_with_retry(path: Path) -> None:
        for attempt in range(8):
            try:
                path.unlink()
                return
            except PermissionError:
                if attempt == 7:
                    raise RuntimeError(f"数据文件仍被占用，无法清除：{path}")
                gc.collect()
                time.sleep(0.1)

    def _validate_generated_directory(self, directory: Path) -> None:
        resolved = directory.resolve()
        if resolved == self.data_directory or not resolved.is_relative_to(self.data_directory):
            raise RuntimeError(f"拒绝清除不安全的数据目录：{resolved}")
