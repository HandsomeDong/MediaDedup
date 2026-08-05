from __future__ import annotations

import os
import contextlib
import secrets
import shutil
import sqlite3
import tempfile
import tomllib
import uuid
from dataclasses import dataclass
from pathlib import Path

from mediadedup.config import app_data_dir


def default_bootstrap_path() -> Path:
    override = os.environ.get("MEDIADEDUP_BOOTSTRAP_FILE")
    if override:
        return Path(override).expanduser().resolve()
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config"))
    return base / "MediaDedup Server" / "bootstrap.toml"


@dataclass(frozen=True, slots=True)
class DataLayout:
    root: Path
    database: Path
    thumbnails: Path
    logs: Path
    temp: Path
    backups: Path
    locks: Path
    config: Path

    @classmethod
    def at(cls, root: Path, *, accept_legacy: bool = True) -> "DataLayout":
        root = Path(root).expanduser().resolve()
        modern_db = root / "database" / "mediadedup.db"
        legacy_db = root / "mediadedup.db"
        database = legacy_db if accept_legacy and legacy_db.exists() and not modern_db.exists() else modern_db
        return cls(root, database, root / "thumbnails", root / "logs", root / "temp",
                   root / "backups", root / "locks", root / "config.toml")

    def ensure(self) -> None:
        for directory in (self.database.parent, self.thumbnails, self.logs, self.temp,
                          self.backups, self.locks):
            directory.mkdir(parents=True, exist_ok=True)


@dataclass(slots=True)
class BootstrapConfig:
    data_root: Path
    bind_host: str = "127.0.0.1"
    port: int = 8765
    api_token: str = ""
    path: Path | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "BootstrapConfig":
        path = Path(path or default_bootstrap_path())
        if not path.exists():
            return cls(app_data_dir().resolve(), api_token=secrets.token_urlsafe(24), path=path)
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        server = raw.get("server", {})
        data = raw.get("data", {})
        return cls(Path(data.get("root", app_data_dir())).expanduser().resolve(),
                   str(server.get("bind_host", "127.0.0.1")), int(server.get("port", 8765)),
                   str(server.get("api_token", "")), path)

    def save(self, path: Path | None = None) -> Path:
        target = Path(path or self.path or default_bootstrap_path())
        target.parent.mkdir(parents=True, exist_ok=True)
        token = self.api_token or secrets.token_urlsafe(24)
        self.api_token = token
        text = ("[data]\n" f'root = "{self.data_root.as_posix()}"\n\n'
                "[server]\n" f'bind_host = "{self.bind_host}"\n' f"port = {self.port}\n"
                f'api_token = "{token}"\n')
        fd, temporary = tempfile.mkstemp(prefix=target.name, suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        self.path = target
        return target


@dataclass(frozen=True, slots=True)
class DataRootValidation:
    path: Path
    valid: bool
    writable: bool
    free_bytes: int
    network_path: bool
    errors: tuple[str, ...]


def validate_data_root(path: Path, minimum_free_bytes: int = 256 * 1024 * 1024) -> DataRootValidation:
    path = Path(path).expanduser()
    errors: list[str] = []
    if not path.is_absolute():
        errors.append("数据目录必须是服务端绝对路径")
    network_path = str(path).startswith(("\\\\", "//"))
    if network_path:
        errors.append("SQLite 数据目录不能位于普通 SMB/NFS 网络共享，请选择后端本地磁盘")
    writable = False
    free = 0
    if not errors:
        try:
            path.mkdir(parents=True, exist_ok=True)
            marker = path / f".mediadedup-write-{uuid.uuid4().hex}"
            marker.write_bytes(b"ok")
            marker.unlink()
            writable = True
            free = shutil.disk_usage(path).free
            if free < minimum_free_bytes:
                errors.append(f"可用空间不足：至少需要 {minimum_free_bytes // 1024 // 1024} MB")
        except OSError as exc:
            errors.append(f"数据目录不可写：{exc}")
    return DataRootValidation(path.resolve(), not errors, writable, free, network_path, tuple(errors))


class DataMigrationService:
    """Copy, verify and atomically switch the data-root pointer; old data is retained."""

    def __init__(self, bootstrap: BootstrapConfig) -> None:
        self.bootstrap = bootstrap

    def migrate(self, target_root: Path, *, active_tasks: int = 0) -> dict[str, object]:
        if active_tasks:
            raise RuntimeError("有扫描任务正在运行，暂停任务后才能迁移数据")
        validation = validate_data_root(target_root)
        if not validation.valid:
            raise ValueError("；".join(validation.errors))
        target = validation.path
        source = DataLayout.at(self.bootstrap.data_root)
        if target == source.root:
            return {"changed": False, "data_root": str(target), "requires_restart": False}
        if any(target.iterdir()):
            raise ValueError("目标数据目录必须为空，以避免覆盖已有数据")
        target.rmdir()
        staging = target.parent / f".{target.name}.migration-{uuid.uuid4().hex}"
        destination = DataLayout.at(staging, accept_legacy=False)
        destination.ensure()
        try:
            if source.database.exists():
                self._backup_database(source.database, destination.database)
                self._verify_database(destination.database)
            for source_dir, destination_dir in ((source.thumbnails, destination.thumbnails),
                                                (source.logs, destination.logs),
                                                (source.backups, destination.backups)):
                if source_dir.exists():
                    shutil.copytree(source_dir, destination_dir, dirs_exist_ok=True)
            if source.config.exists():
                shutil.copy2(source.config, destination.config)
            os.replace(staging, target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        self.bootstrap.data_root = target
        self.bootstrap.save()
        return {"changed": True, "data_root": str(target), "requires_restart": True,
                "old_data_root": str(source.root)}

    @staticmethod
    def _backup_database(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(source)) as src, contextlib.closing(sqlite3.connect(destination)) as dst:
            src.execute("PRAGMA wal_checkpoint(PASSIVE)")
            src.backup(dst)
            dst.commit()

    @staticmethod
    def _verify_database(path: Path) -> None:
        with contextlib.closing(sqlite3.connect(path)) as connection:
            result = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise RuntimeError(f"迁移后的数据库校验失败：{result}")
            connection.execute("SELECT version FROM schema_migration ORDER BY version DESC LIMIT 1").fetchone()
