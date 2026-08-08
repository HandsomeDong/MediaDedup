from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Callable
from dataclasses import dataclass

from send2trash import send2trash

from mediadedup.db import Database
from mediadedup.platform import normalize_path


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
        self.permanent_delete = (sys.platform.startswith("linux") if permanent_delete is None
                                 and trash_function is None else bool(permanent_delete))

    @property
    def deletion_mode(self) -> str:
        return "permanent" if self.permanent_delete else "recycle_bin"

    def _remove(self, source: Path) -> None:
        if not self.permanent_delete:
            self._trash(str(source))
        elif source.is_dir() and not source.is_symlink():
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

    def validate_project_paths(self, project_id: int, sources: list[Path]) -> tuple[Path, list[Path]]:
        project = self.database.get_project(project_id)
        if not project:
            raise ValueError("扫描项目不存在")
        root = Path(project["path"]).resolve(strict=True)
        if not sources:
            raise ValueError("没有选择要从项目删除的文件或文件夹")
        resolved = [Path(source).resolve(strict=True) for source in sources]
        for source in resolved:
            if source == root:
                raise ValueError("不能删除项目根目录；如需移除项目，请使用“删除项目记录”。")
            if not source.is_relative_to(root):
                raise ValueError(f"所选内容不在当前项目目录中：{source}\n项目目录：{root}")
        # Selecting a folder already covers any selected descendants.
        collapsed: list[Path] = []
        for source in sorted(set(resolved), key=lambda value: len(value.parts)):
            if not any(source.is_relative_to(parent) for parent in collapsed):
                collapsed.append(source)
        return root, collapsed

    def recycle_project_paths(self, project_id: int, sources: list[Path],
                              progress: Callable[[int, int, str], None] | None = None) -> "ProjectRecycleResult":
        _root, targets = self.validate_project_paths(project_id, sources)
        with self.database.connect() as con:
            member_ids = [int(row[0]) for row in con.execute(
                "SELECT media_id FROM scan_project_media WHERE project_id=?", (project_id,))]
        media_rows = [(media_id, self.database.resolve_media_path(media_id, project_id).resolve(strict=False))
                      for media_id in member_ids]
        deleted_media = 0
        for index, target in enumerate(targets, start=1):
            affected = [media_id for media_id, media_path in media_rows
                        if media_path == target or media_path.is_relative_to(target)]
            try:
                self._remove(target)
            except Exception as exc:
                self.database.record_audit(self._audit_action(project=True), target, None, False, exc)
                operation = "永久删除" if self.permanent_delete else "移入回收站"
                raise RuntimeError(f"{operation}失败：{target}\n{exc}") from exc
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
        self.database.refresh_project_stats(project_id)
        return ProjectRecycleResult(len(targets), deleted_media)

    def _delete_media_records(self, media_ids: list[int]) -> None:
        for offset in range(0, len(media_ids), 500):
            batch = media_ids[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            with self.database.transaction() as con:
                con.execute(f"DELETE FROM media_item WHERE id IN ({placeholders})", batch)


@dataclass(frozen=True, slots=True)
class ProjectRecycleResult:
    moved_targets: int
    deleted_media_records: int


@dataclass(frozen=True, slots=True)
class BatchRecycleResult:
    successful: list[Path]
    failures: list[tuple[Path, str]]
