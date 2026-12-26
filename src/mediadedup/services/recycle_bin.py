from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
import threading
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from send2trash import send2trash

from mediadedup.db import Database
from mediadedup.platform import normalize_path


def deletion_version(info: os.stat_result) -> str:
    """Opaque change detector shared by the browser listing and final check."""
    fields = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(fields).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class ProjectTarget:
    path: Path
    directory: bool
    version: str

    @classmethod
    def capture(cls, path: Path) -> "ProjectTarget":
        info = path.lstat()
        if (stat.S_ISLNK(info.st_mode) or path.resolve(strict=True) != path
                or (os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            raise ValueError(f"不能通过符号链接或重解析点删除内容：{path}")
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ValueError(f"只能删除普通文件或目录：{path}")
        return cls(path, stat.S_ISDIR(info.st_mode), deletion_version(info))


class RecycleBinService:
    """Delete media according to the server platform's explicit policy.

    Windows uses the operating-system Recycle Bin.  Linux permanently removes
    the target because freedesktop trash directories on NAS bind mounts are not
    managed by the Windows or Synology recycle-bin user interface.
    """

    def __init__(self, database: Database, trash_function: Callable[[str], None] | None = None,
                 permanent_delete: bool | None = None) -> None:
        self.database = database
        self._trash = trash_function or send2trash
        self._reservation_lock = threading.Lock()
        self._deleting: set[Path] = set()
        self.permanent_delete = (sys.platform.startswith("linux") if permanent_delete is None
                                 and trash_function is None else bool(permanent_delete))

    @property
    def deletion_mode(self) -> str:
        return "permanent" if self.permanent_delete else "recycle_bin"

    def _remove(self, source: Path, *, directory: bool = False) -> None:
        if not self.permanent_delete:
            self._trash(str(source))
        elif directory:
            shutil.rmtree(source)
        else:
            source.unlink()

    def _audit_action(self, project: bool = False) -> str:
        if self.permanent_delete:
            return "project_permanent_delete" if project else "permanent_delete"
        return "project_recycle" if project else "recycle_bin"

    def recycle(self, source: Path, media_id: int) -> None:
        source = Path(source)
        if not source.is_file():
            error = FileNotFoundError(f"文件不存在或当前磁盘离线：{source}")
            self.database.record_audit(self._audit_action(), source, None, False, error)
            raise error
        with self.database.connect() as con:
            media = con.execute("SELECT id FROM media_item WHERE id=?", (media_id,)).fetchone()
            project_ids = [int(row[0]) for row in con.execute(
                "SELECT project_id FROM scan_project_media WHERE media_id=?", (media_id,))]
        authoritative = self.database.resolve_media_path(media_id) if media else None
        if not media or authoritative is None or normalize_path(authoritative) != normalize_path(source):
            error = ValueError(f"媒体库记录与所选文件不一致，已取消操作：{source}")
            self.database.record_audit(self._audit_action(), source, None, False, error)
            raise error
        try:
            self._remove(source)
        except Exception as exc:
            self.database.record_audit(self._audit_action(), source, None, False, exc)
            raise
        try:
            with self.database.transaction() as con:
                if con.execute("DELETE FROM media_item WHERE id=?", (media_id,)).rowcount != 1:
                    raise RuntimeError("媒体库记录不存在，无法完成清理")
            for project_id in project_ids:
                self.database.refresh_project_stats(project_id)
            self.database.record_audit(self._audit_action(), source, None, True)
        except Exception as exc:
            action = "permanent_delete_cleanup" if self.permanent_delete else "recycle_bin_cleanup"
            self.database.record_audit(action, source, None, False, exc)
            result = "文件已永久删除" if self.permanent_delete else "文件已进入回收站"
            raise RuntimeError(f"{result}，但媒体库清理失败：{source}\n{exc}") from exc

    def recycle_many(self, entries: list[tuple[Path, int]],
                     progress: Callable[[int, int, Path], None] | None = None) -> "BatchRecycleResult":
        """Recycle distinct media one by one so one failure cannot corrupt the remaining batch."""
        unique: dict[int, Path] = {}
        for path, media_id in entries:
            unique.setdefault(int(media_id), Path(path))
        successful: list[Path] = []
        failures: list[tuple[Path, str]] = []
        total = len(unique)
        for index, (media_id, path) in enumerate(unique.items(), start=1):
            try:
                self.recycle(path, media_id)
                successful.append(path)
            except Exception as exc:
                failures.append((path, str(exc)))
            if progress:
                progress(index, total, path)
        return BatchRecycleResult(successful, failures)

    def prepare_project_paths(self, project_id: int, sources: list[Path],
                              expected_versions: list[str] | None = None) -> tuple[Path, list[ProjectTarget]]:
        project = self.database.get_project(project_id)
        if not project:
            raise ValueError("扫描项目不存在")
        if not sources:
            raise ValueError("没有选择要从项目删除的文件或文件夹")
        if expected_versions is not None and len(expected_versions) != len(sources):
            raise ValueError("选择信息不完整，请重新选择要删除的内容")
        configured = Path(project["path"])
        root = configured.resolve(strict=True)
        selected: dict[Path, ProjectTarget] = {}
        for i, source in enumerate(sources):
            source = Path(source)
            if ".." in source.parts or not source.is_absolute():
                raise ValueError("请使用项目目录内的绝对路径")
            # A configured project root can itself be an alias. Never follow
            # links inside the project to delete their destination.
            path = root / source.relative_to(configured) if source.is_relative_to(configured) else source
            if path == root:
                raise ValueError("不能删除项目根目录；如需移除项目，请使用“删除项目记录”。")
            if not path.is_relative_to(root):
                raise ValueError(f"所选内容不在当前项目目录中：{source}\n项目目录：{root}")
            target = ProjectTarget.capture(path)
            if expected_versions is not None and target.version != expected_versions[i]:
                raise ValueError(f"目标已变化，请重新选择并确认：{source}")
            selected[path] = target

        # Do not visit a selected child after deleting its parent.
        targets = [item for path, item in selected.items()
                   if not any(parent in selected for parent in path.parents)]
        return root, targets

    def validate_project_paths(self, project_id: int, sources: list[Path]) -> tuple[Path, list[Path]]:
        root, targets = self.prepare_project_paths(project_id, sources)
        return root, [item.path for item in targets]

    @contextmanager
    def _reserve_paths(self, targets: list[ProjectTarget]) -> Iterator[None]:
        paths = {target.path for target in targets}
        # Only protect the in-memory reservation. Other requests must never
        # wait on disk I/O while holding this mutex.
        with self._reservation_lock:
            if (not paths.isdisjoint(self._deleting)
                    or any(parent in self._deleting for path in paths for parent in path.parents)
                    or any(parent in paths for path in self._deleting for parent in path.parents)):
                raise RuntimeError("所选文件或目录正在删除，请勿重复提交")
            self._deleting.update(paths)
        try:
            yield
        finally:
            with self._reservation_lock:
                self._deleting.difference_update(paths)

    def recycle_project_paths(self, project_id: int, sources: list[Path],
                              progress: Callable[[int, int, str], None] | None = None,
                              *, expected_versions: list[str] | None = None) -> "ProjectRecycleResult":
        try:
            root, targets = self.prepare_project_paths(project_id, sources, expected_versions)
            with self._reserve_paths(targets):
                return self._delete_project_targets(project_id, root, targets, progress)
        except FileNotFoundError as exc:
            raise RuntimeError("目标已不存在或存储已离线，请刷新后重试") from exc
        except PermissionError as exc:
            raise RuntimeError("没有权限访问所选路径，请检查存储权限") from exc

    def _delete_project_targets(self, project_id: int, root: Path, targets: list[ProjectTarget],
                                progress: Callable[[int, int, str], None] | None) -> "ProjectRecycleResult":
        deleted_media = 0
        changed = False
        try:
            # Fetch each result completely. No read/write transaction spans
            # filesystem operations, even when a whole directory is removed.
            with closing(self.database.connect()) as con:
                for index, item in enumerate(targets, start=1):
                    target = item.path
                    affected = self.database.project_deletion_ids(
                        con, project_id, root, target, directory=item.directory)
                    current = con.execute("SELECT path FROM scan_project WHERE id=?", (project_id,)).fetchone()
                    if not current or Path(current[0]).resolve(strict=True) != root:
                        raise RuntimeError("项目目录已变化，已停止删除，请刷新项目")
                    if ProjectTarget.capture(target) != item:
                        raise RuntimeError(f"目标已变化，已停止删除，请重新确认：{target}")
                    try:
                        self._remove(target, directory=item.directory)
                    except Exception as exc:
                        self.database.record_audit(self._audit_action(project=True), target, None, False, exc)
                        operation = "永久删除" if self.permanent_delete else "移入回收站"
                        raise RuntimeError(f"{operation}失败：{target}\n{exc}") from exc
                    changed = True
                    try:
                        self._delete_media_records(affected)
                    except Exception as exc:
                        action = "project_permanent_delete_cleanup" if self.permanent_delete else "project_recycle_cleanup"
                        self.database.record_audit(action, target, None, False, exc)
                        result = "内容已永久删除" if self.permanent_delete else "内容已进入回收站"
                        raise RuntimeError(f"{result}，但媒体库清理失败：{target}\n{exc}") from exc
                    deleted_media += len(affected)
                    self.database.record_audit(self._audit_action(project=True), target, None, True)
                    if progress:
                        operation = "已永久删除" if self.permanent_delete else "已移入回收站"
                        progress(index, len(targets), f"{operation}：{target.name}")
        finally:
            if changed:
                self.database.refresh_project_stats(project_id)
        return ProjectRecycleResult(len(targets), deleted_media)

    def _delete_media_records(self, media_ids: list[int]) -> None:
        if not media_ids:
            return
        # Batch SQL parameters, but commit all records for a folder together.
        with self.database.transaction() as con:
            for offset in range(0, len(media_ids), 500):
                batch = media_ids[offset:offset + 500]
                placeholders = ",".join("?" for _ in batch)
                con.execute(f"DELETE FROM media_item WHERE id IN ({placeholders})", batch)


@dataclass(frozen=True, slots=True)
class ProjectRecycleResult:
    moved_targets: int
    deleted_media_records: int


@dataclass(frozen=True, slots=True)
class BatchRecycleResult:
    successful: list[Path]
    failures: list[tuple[Path, str]]
