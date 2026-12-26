from __future__ import annotations

import contextlib
import json
import os
import queue
import sqlite3
import threading
import traceback
from concurrent.futures import Future
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from mediadedup.models import InventoryItem, MatchResult
from mediadedup.platform import get_file_identity, normalize_path


class Database:
    """SQLite data layer. Writes can be serialized through one writer thread."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_queue: queue.Queue[tuple[Callable[[sqlite3.Connection], Any], Future[Any]] | None] = queue.Queue()
        self._writer: threading.Thread | None = None

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.create_function(
            "parent_folder", 1,
            lambda value: os.path.normpath(str(Path(str(value)).parent)) if value else "",
            deterministic=True,
        )
        connection.create_function(
            "project_path", 2,
            lambda root, relative: str(Path(str(root)) / str(relative))
            if root and relative else None,
            deterministic=True,
        )
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def migrate(self) -> None:
        with self.connect() as connection:
            self.migrate_connection(connection)

    @staticmethod
    def migrate_connection(connection: sqlite3.Connection) -> None:
        """Use the same feature schema for the library and in-memory upload indexes."""
        migration_dir = Path(__file__).parent / "migrations"
        connection.execute("CREATE TABLE IF NOT EXISTS schema_migration (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        applied = {row[0] for row in connection.execute("SELECT version FROM schema_migration")}
        for file in sorted(migration_dir.glob("[0-9][0-9][0-9]_*.sql")):
            version = int(file.name.split("_", 1)[0])
            if version in applied:
                continue
            script = file.read_text(encoding="utf-8")
            try:
                connection.executescript(f"BEGIN IMMEDIATE;\n{script}\nINSERT INTO schema_migration(version) VALUES ({version});\nCOMMIT;")
            except Exception:
                connection.rollback()
                raise

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def start_writer(self) -> None:
        if self._writer and self._writer.is_alive():
            return
        self._writer = threading.Thread(target=self._writer_loop, name="sqlite-writer", daemon=True)
        self._writer.start()

    def _writer_loop(self) -> None:
        connection = self.connect()
        try:
            while True:
                entry = self._write_queue.get()
                if entry is None:
                    break
                operation, future = entry
                try:
                    connection.execute("BEGIN IMMEDIATE")
                    result = operation(connection)
                    connection.commit()
                    future.set_result(result)
                except BaseException as exc:
                    connection.rollback()
                    future.set_exception(exc)
        finally:
            connection.close()

    def submit_write(self, operation: Callable[[sqlite3.Connection], Any]) -> Future[Any]:
        self.start_writer()
        future: Future[Any] = Future()
        self._write_queue.put((operation, future))
        return future

    def close(self) -> None:
        if self._writer and self._writer.is_alive():
            self._write_queue.put(None)
            self._writer.join(timeout=10)

    def upsert_root(self, path: Path, normalized_path: str, volume_id: str | None, online: bool = True) -> int:
        with self.transaction() as con:
            con.execute(
                """INSERT INTO root_directory(path, normalized_path, device_or_volume_id, is_online, last_seen_at)
                   VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(normalized_path) DO UPDATE SET path=excluded.path,
                   device_or_volume_id=excluded.device_or_volume_id, is_online=excluded.is_online,
                   last_seen_at=CASE WHEN excluded.is_online THEN CURRENT_TIMESTAMP ELSE root_directory.last_seen_at END,
                   updated_at=CURRENT_TIMESTAMP""",
                (str(path), normalized_path, volume_id, int(online)),
            )
            return int(con.execute("SELECT id FROM root_directory WHERE normalized_path=?", (normalized_path,)).fetchone()[0])

    def set_root_online(self, root_id: int, online: bool) -> None:
        with self.transaction() as con:
            con.execute("UPDATE root_directory SET is_online=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(online), root_id))

    def update_root_health(self, root_id: int, state: str, error: str | None = None) -> None:
        with self.transaction() as con:
            con.execute("""UPDATE root_directory SET health_state=?,is_online=?,last_probe_at=CURRENT_TIMESTAMP,
                last_probe_error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (state, int(state == "available"), error[:2000] if error else None, root_id))

    def update_job_storage_state(self, job_id: int, status: str, storage_state: str,
                                 error: str | None = None, retry_count: int = 0,
                                 retry_delay_seconds: float | None = None) -> None:
        if status not in {"waiting_for_storage", "retrying", "running", "paused", "failed"}:
            raise ValueError(f"未知存储等待状态：{status}")
        with self.transaction() as con:
            con.execute("""UPDATE scan_job SET status=?,storage_state=?,last_storage_error=?,retry_count=?,
                wait_started_at=CASE WHEN ?='waiting_for_storage' THEN COALESCE(wait_started_at,CURRENT_TIMESTAMP)
                                     WHEN ?='running' THEN NULL ELSE wait_started_at END,
                next_retry_at=CASE WHEN ? IS NULL THEN NULL ELSE datetime('now', '+' || CAST(? AS TEXT) || ' seconds') END,
                heartbeat_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (status, storage_state, error[:2000] if error else None, retry_count,
                 status, status, retry_delay_seconds, retry_delay_seconds, job_id))

    def upsert_media(self, root_id: int, item: InventoryItem,
                     existing_media_id: int | None = None) -> tuple[int, bool]:
        """Return media id and whether content metadata changed."""
        with self.transaction() as con:
            previous = (con.execute("SELECT * FROM media_item WHERE id=?", (existing_media_id,)).fetchone()
                        if existing_media_id is not None else None)
            if previous is None:
                previous = con.execute("SELECT * FROM media_item WHERE normalized_path=?", (item.normalized_path,)).fetchone()
            if previous is None and item.file_identity:
                previous = con.execute(
                    "SELECT * FROM media_item WHERE device_or_volume_id=? AND file_identity=?",
                    (item.device_or_volume_id, item.file_identity),
                ).fetchone()
            changed = previous is None or previous["scan_status"] != "featured" or any((
                previous["file_size"] != item.file_size,
                previous["modified_time_ns"] != item.modified_time_ns,
                (previous["file_identity"] or "") != (item.file_identity or ""),
            ))
            next_status = ("pending" if changed and item.readable
                           else (previous["scan_status"] if previous and item.readable else
                                 ("inventoried" if item.readable else "error")))
            values = (
                root_id, str(item.path), item.normalized_path, item.media_type.value, item.extension,
                item.file_size, item.modified_time_ns, item.created_time_ns, item.device_or_volume_id,
                item.file_identity, item.width, item.height, item.duration_ms, item.fps, item.bitrate,
                item.codec, next_status,
                int(item.readable),
            )
            if previous:
                con.execute(
                    """UPDATE media_item SET root_id=?,path=?,normalized_path=?,media_type=?,extension=?,file_size=?,
                    modified_time_ns=?,created_time_ns=?,device_or_volume_id=?,file_identity=?,width=?,height=?,
                    duration_ms=?,fps=?,bitrate=?,codec=?,scan_status=?,is_available=?,last_seen_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    values + (previous["id"],),
                )
                return int(previous["id"]), changed
            cursor = con.execute(
                """INSERT INTO media_item(root_id,path,normalized_path,media_type,extension,file_size,modified_time_ns,
                created_time_ns,device_or_volume_id,file_identity,width,height,duration_ms,fps,bitrate,codec,scan_status,
                is_available) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values,
            )
            return int(cursor.lastrowid), True

    def create_job(self, mode: str, roots: list[Path], project_id: int | None = None,
                   target_project_id: int | None = None) -> int:
        with self.transaction() as con:
            cursor = con.execute(
                "INSERT INTO scan_job(mode,status,roots_json,started_at,project_id,target_project_id) VALUES (?, 'running', ?, CURRENT_TIMESTAMP, ?, ?)",
                (mode, json.dumps([str(p) for p in roots], ensure_ascii=False), project_id, target_project_id),
            )
            return int(cursor.lastrowid)

    def create_project(self, name: str, path: Path) -> int:
        name = name.strip()
        path = Path(path).expanduser()
        if not path.is_absolute():
            raise ValueError("项目路径必须是存在的绝对目录")
        path = Path(os.path.abspath(os.path.normpath(str(path))))
        if not name:
            raise ValueError("项目名称不能为空")
        if not path.is_dir():
            raise ValueError("项目路径必须是存在的绝对目录")
        normalized = normalize_path(path)
        volume_id, _ = get_file_identity(path)
        root_id = self.upsert_root(path, normalize_path(path), volume_id, path.is_dir())
        with self.transaction() as con:
            cursor = con.execute(
                """INSERT INTO scan_project(name,path,normalized_path,root_id,is_online)
                   VALUES (?,?,?,?,?)""", (name, str(path), normalized, root_id, int(path.is_dir())))
            return int(cursor.lastrowid)

    def list_projects(self) -> list[sqlite3.Row]:
        with contextlib.closing(self.connect()) as con:
            return list(con.execute("SELECT * FROM scan_project ORDER BY name COLLATE NOCASE"))

    def get_project(self, project_id: int) -> sqlite3.Row | None:
        with contextlib.closing(self.connect()) as con:
            return con.execute("SELECT * FROM scan_project WHERE id=?", (project_id,)).fetchone()

    def rename_project(self, project_id: int, name: str) -> bool:
        """Rename only the database project label; paths and media are untouched."""
        name = name.strip()
        if not name:
            raise ValueError("项目名称不能为空")
        try:
            with self.transaction() as con:
                cursor = con.execute(
                    "UPDATE scan_project SET name=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (name, project_id),
                )
                if cursor.rowcount == 0:
                    raise ValueError("项目不存在或已被删除")
                return True
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"项目名称已存在：{name}") from exc

    def add_project_exclusion(self, project_id: int, relative_path: Path, path_type: str) -> int:
        if path_type not in {"file", "folder"}:
            raise ValueError("排除项类型必须是文件或文件夹")
        display_path = os.path.normpath(str(relative_path))
        if display_path in {"", "."}:
            raise ValueError("不能排除整个项目根目录")
        normalized = os.path.normcase(display_path) if os.name == "nt" else display_path
        with self.transaction() as con:
            con.execute("""INSERT INTO project_scan_exclusion
                (project_id,relative_path,normalized_relative_path,path_type) VALUES (?,?,?,?)
                ON CONFLICT(project_id,normalized_relative_path) DO UPDATE SET
                relative_path=excluded.relative_path,path_type=excluded.path_type""",
                (project_id, display_path, normalized, path_type))
            row = con.execute("""SELECT id FROM project_scan_exclusion
                WHERE project_id=? AND normalized_relative_path=?""", (project_id, normalized)).fetchone()
            return int(row[0])

    def list_project_exclusions(self, project_id: int) -> list[sqlite3.Row]:
        with self.connect() as con:
            return list(con.execute("""SELECT * FROM project_scan_exclusion WHERE project_id=?
                ORDER BY path_type DESC,relative_path""", (project_id,)))

    def remove_project_exclusions(self, project_id: int, exclusion_ids: Iterable[int]) -> int:
        ids = [int(value) for value in exclusion_ids]
        if not ids:
            return 0
        placeholders = ",".join("?" for _ in ids)
        with self.transaction() as con:
            cursor = con.execute(
                f"DELETE FROM project_scan_exclusion WHERE project_id=? AND id IN ({placeholders})",
                (project_id, *ids))
            return cursor.rowcount

    def remove_exclusions_create_scan(self, project_id: int, exclusion_ids: Iterable[int],
                                      roots: list[Path]) -> tuple[int, int]:
        """Atomically remove exclusions and create their durable additive scan."""
        ids = list(dict.fromkeys(int(value) for value in exclusion_ids))
        if not ids or not roots:
            raise ValueError("取消排除扫描缺少排除项或有效路径")
        roots_json = json.dumps([str(path) for path in roots], ensure_ascii=False)
        placeholders = ",".join("?" for _ in ids)
        with self.transaction() as con:
            removed = con.execute(
                f"DELETE FROM project_scan_exclusion WHERE project_id=? AND id IN ({placeholders})",
                (project_id, *ids),
            ).rowcount
            if removed != len(ids):
                raise RuntimeError("排除项发生并发变化，未启动扫描")
            batch_id = int(con.execute("""INSERT INTO project_incremental_batch
                (project_id,mode,status,roots_json) VALUES (?,'add','running',?)""",
                (project_id, roots_json)).lastrowid)
            job_id = int(con.execute("""INSERT INTO scan_job
                (mode,status,roots_json,started_at,target_project_id,phase)
                VALUES ('project_unexclude','running',?,CURRENT_TIMESTAMP,?,'inventory')""",
                (roots_json, project_id)).lastrowid)
            con.execute("UPDATE project_incremental_batch SET scan_job_id=? WHERE id=?",
                        (job_id, batch_id))
        return batch_id, job_id

    def update_project_path(self, project_id: int, path: Path) -> None:
        with self.connect() as con:
            active_before_write = con.execute("""SELECT id,status FROM scan_job
                WHERE (project_id=? OR target_project_id=?)
                  AND status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY id DESC LIMIT 1""", (project_id, project_id)).fetchone()
            project_exists = con.execute(
                "SELECT 1 FROM scan_project WHERE id=?", (project_id,)).fetchone()
        if project_exists is None:
            raise KeyError(project_id)
        if active_before_write is not None:
            raise RuntimeError(
                f"project has unfinished job #{active_before_write['id']} "
                f"({active_before_write['status']}); finish or cancel it before relocating"
            )
        path = Path(path).expanduser()
        if not path.is_absolute():
            raise ValueError("请选择存在的绝对目录")
        path = Path(os.path.abspath(os.path.normpath(str(path))))
        if not path.is_dir():
            raise ValueError("请选择存在的绝对目录")
        volume_id, _ = get_file_identity(path)
        root_id = self.upsert_root(path, normalize_path(path), volume_id, True)
        normalized = normalize_path(path)
        with self.transaction() as con:
            active = con.execute("""SELECT id,status FROM scan_job
                WHERE (project_id=? OR target_project_id=?)
                  AND status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY id DESC LIMIT 1""", (project_id, project_id)).fetchone()
            if active is not None:
                raise RuntimeError(
                    f"项目仍有关联任务 #{active['id']}（{active['status']}），请先完成或取消任务再修改地址"
                )
            con.execute("""UPDATE scan_project SET path=?,normalized_path=?,root_id=?,is_online=1,
                           updated_at=CURRENT_TIMESTAMP WHERE id=?""", (str(path), normalized, root_id, project_id))

    def set_project_online(self, project_id: int, online: bool) -> None:
        with self.transaction() as con:
            con.execute("UPDATE scan_project SET is_online=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (int(online), project_id))

    def set_project_scan_state(self, project_id: int, state: str, *, job_id: int | None = None,
                               done: int | None = None, total: int | None = None,
                               current_path: Path | str | None = None, error: str | None = None) -> None:
        allowed_states = {"idle", "scanning", "waiting_for_storage", "retrying", "paused",
                          "cancelling", "cancelled", "completed", "error"}
        if state not in allowed_states:
            raise ValueError(f"未知项目扫描状态：{state}")
        fields = ["scan_state=?", "updated_at=CURRENT_TIMESTAMP"]
        values: list[Any] = [state]
        for field, value in (("current_job_id", job_id), ("scan_progress_done", done),
                             ("scan_progress_total", total), ("current_scan_path", current_path)):
            if value is not None:
                fields.append(f"{field}=?"); values.append(str(value) if field == "current_scan_path" else value)
        if error is not None:
            fields.append("last_scan_error=?"); values.append(error[:2000])
        elif state in {"scanning", "completed"}:
            fields.append("last_scan_error=NULL")
        if state in {"completed", "cancelled"}:
            fields.append("current_scan_path=NULL")
        values.append(project_id)
        with self.transaction() as con:
            con.execute(f"UPDATE scan_project SET {', '.join(fields)} WHERE id=?", values)

    def delete_project(self, project_id: int) -> None:
        """Delete database records only; user media files are never touched."""
        self.reconcile_task_states()
        with self.transaction() as con:
            project = con.execute("SELECT id FROM scan_project WHERE id=?", (project_id,)).fetchone()
            if project is None:
                raise KeyError(project_id)
            active = con.execute("""SELECT id,status FROM scan_job
                WHERE (project_id=? OR target_project_id=?)
                  AND status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                ORDER BY id DESC LIMIT 1""", (project_id, project_id)).fetchone()
            if active is not None:
                raise RuntimeError(
                    f"项目仍有关联任务 #{active['id']}（{active['status']}），请先取消该任务再删除项目"
                )
            con.execute("CREATE TEMP TABLE IF NOT EXISTS project_delete_media(media_id INTEGER PRIMARY KEY)")
            con.execute("DELETE FROM project_delete_media")
            con.execute("INSERT INTO project_delete_media SELECT media_id FROM scan_project_media WHERE project_id=?", (project_id,))
            con.execute("""INSERT OR IGNORE INTO project_delete_media
                SELECT i.media_id FROM project_incremental_item i
                JOIN project_incremental_batch b ON b.id=i.batch_id
                WHERE b.project_id=?""", (project_id,))
            con.execute("DELETE FROM scan_project WHERE id=?", (project_id,))
            con.execute("""DELETE FROM duplicate_match WHERE id IN (
                SELECT d.id FROM duplicate_match d
                WHERE NOT EXISTS (SELECT 1 FROM project_duplicate_match p WHERE p.duplicate_match_id=d.id)
                  AND NOT EXISTS (SELECT 1 FROM project_incremental_match b WHERE b.duplicate_match_id=d.id))""")
            con.execute("""DELETE FROM media_item WHERE id IN (SELECT media_id FROM project_delete_media)
                           AND NOT EXISTS (SELECT 1 FROM scan_project_media pm WHERE pm.media_id=media_item.id)
                           AND NOT EXISTS (SELECT 1 FROM project_incremental_item pi WHERE pi.media_id=media_item.id)""")
            # Once the final project is removed, standalone rows left by old
            # failed scans have no user-visible owner and must not keep the
            # dashboard populated forever.
            con.execute("""DELETE FROM media_item
                WHERE NOT EXISTS (SELECT 1 FROM scan_project LIMIT 1)
                  AND NOT EXISTS (SELECT 1 FROM scan_project_media pm WHERE pm.media_id=media_item.id)
                  AND NOT EXISTS (SELECT 1 FROM project_incremental_item pi WHERE pi.media_id=media_item.id)""")
            con.execute("DROP TABLE project_delete_media")

    @staticmethod
    def _relative_project_path(root: Path, path: Path) -> tuple[str, str]:
        try:
            relative = Path(path).resolve(strict=False).relative_to(Path(root).resolve(strict=False))
        except (OSError, ValueError) as exc:
            raise ValueError(f"文件不在项目目录中：{path}") from exc
        display = os.path.normpath(str(relative))
        parts = Path(display).parts
        if display in {"", "."} or Path(display).is_absolute() or ".." in parts:
            raise ValueError(f"无效的项目相对路径：{display}")
        normalized = os.path.normcase(display) if os.name == "nt" else display
        return display, normalized

    def project_media_id_for_path(self, project_id: int, path: Path) -> int | None:
        project = self.get_project(project_id)
        if project is None:
            raise KeyError(project_id)
        _display, normalized = self._relative_project_path(Path(project["path"]), path)
        with contextlib.closing(self.connect()) as con:
            row = con.execute("""SELECT media_id FROM scan_project_media
                WHERE project_id=? AND normalized_relative_path=?""",
                (project_id, normalized)).fetchone()
        return int(row[0]) if row is not None else None

    @staticmethod
    def project_deletion_ids(con: sqlite3.Connection, project_id: int, root: Path,
                             target: Path, *, directory: bool) -> list[int]:
        """Match only this project's members, including unavailable and legacy rows."""
        relative = os.path.normcase(str(target.relative_to(root)))
        absolute = normalize_path(target)
        # Keep these as separate indexed queries. CROSS JOIN starts the legacy
        # lookup at the unique absolute path index, not at all project members.
        current = """SELECT media_id FROM scan_project_media
            WHERE project_id=? AND normalized_relative_path"""
        legacy = """SELECT m.id FROM media_item m CROSS JOIN scan_project_media pm
            WHERE pm.project_id=? AND pm.media_id=m.id AND pm.relative_path IS NULL
              AND pm.normalized_relative_path IS NULL AND m.normalized_path"""
        ids = []
        for query, column, path in ((current, "normalized_relative_path", relative),
                                    (legacy, "m.normalized_path", absolute)):
            ids.extend(row[0] for row in con.execute(query + "=?", (project_id, path)))
            if directory:
                # BINARY range [folder + separator, folder + next character).
                # This respects case and component boundaries even for %, _ and [.
                lower = path + os.sep
                upper = path + chr(ord(os.sep) + 1)
                ids.extend(row[0] for row in con.execute(
                    query + f">=? AND {column}<?", (project_id, lower, upper)))
        return ids

    def link_project_media(self, project_id: int, media_id: int, job_id: int,
                           path: Path | None = None) -> None:
        project = self.get_project(project_id)
        if project is None:
            raise KeyError(project_id)
        legacy_path_lookup = path is None
        if legacy_path_lookup:
            with self.connect() as con:
                row = con.execute("SELECT path FROM media_item WHERE id=?", (media_id,)).fetchone()
            if row is None:
                raise KeyError(media_id)
            path = Path(row["path"])
        try:
            relative, normalized = self._relative_project_path(Path(project["path"]), path)
        except ValueError:
            if not legacy_path_lookup:
                raise
            # Compatibility for pre-relative-path callers and unusual legacy
            # memberships. New scanner calls always provide and validate path.
            relative = normalized = None
        with self.transaction() as con:
            con.execute("""INSERT INTO scan_project_media
                (project_id,media_id,last_seen_job_id,is_available,relative_path,normalized_relative_path)
                VALUES (?,?,?,1,?,?) ON CONFLICT(project_id,media_id) DO UPDATE SET
                last_seen_job_id=excluded.last_seen_job_id,is_available=1,
                relative_path=excluded.relative_path,
                normalized_relative_path=excluded.normalized_relative_path,
                last_seen_at=CURRENT_TIMESTAMP""",
                (project_id, media_id, job_id, relative, normalized))

    @staticmethod
    def available_project_path(con: sqlite3.Connection, project_id: int, media_id: int) -> Path:
        """Resolve a current membership without falling back to another project."""
        row = con.execute("""SELECT COALESCE(project_path(p.path, pm.relative_path), m.path)
            FROM scan_project_media pm JOIN scan_project p ON p.id=pm.project_id
            JOIN media_item m ON m.id=pm.media_id
            WHERE pm.project_id=? AND pm.media_id=? AND pm.is_available=1""",
            (project_id, media_id)).fetchone()
        if row is None:
            raise KeyError(media_id)
        return Path(row[0])

    def resolve_media_path(self, media_id: int, project_id: int | None = None) -> Path:
        with self.connect() as con:
            params: tuple[Any, ...]
            project_filter = ""
            if project_id is None:
                params = (media_id,)
            else:
                project_filter = " AND pm.project_id=?"
                params = (media_id, project_id)
            location = con.execute("""SELECT p.path project_path,pm.relative_path
                FROM scan_project_media pm JOIN scan_project p ON p.id=pm.project_id
                WHERE pm.media_id=? AND pm.relative_path IS NOT NULL""" + project_filter +
                " ORDER BY pm.is_available DESC,pm.project_id LIMIT 1", params).fetchone()
            if location is not None:
                return Path(location["project_path"]) / str(location["relative_path"])
            row = con.execute("SELECT path FROM media_item WHERE id=?", (media_id,)).fetchone()
        if row is None:
            raise KeyError(media_id)
        return Path(row["path"])

    def project_has_media(self, project_id: int, media_id: int) -> bool:
        """Return whether a media row was already associated with this project."""
        with self.connect() as con:
            return con.execute(
                "SELECT 1 FROM scan_project_media WHERE project_id=? AND media_id=? LIMIT 1",
                (project_id, media_id),
            ).fetchone() is not None

    def finalize_project_inventory(self, project_id: int, job_id: int) -> None:
        with self.transaction() as con:
            con.execute("""UPDATE scan_project_media SET is_available=0
                           WHERE project_id=? AND COALESCE(last_seen_job_id,0)<>?""", (project_id, job_id))
            stats = con.execute("""SELECT COUNT(*),COALESCE(SUM(m.file_size),0),
                SUM(CASE WHEN m.media_type='image' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.media_type='video' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.media_type='animated' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.scan_status='error' THEN 1 ELSE 0 END)
                FROM scan_project_media pm JOIN media_item m ON m.id=pm.media_id
                WHERE pm.project_id=? AND pm.is_available=1""", (project_id,)).fetchone()
            con.execute("""UPDATE scan_project SET is_online=1,total_count=?,total_bytes=?,image_count=?,video_count=?,
                           animated_count=?,unreadable_count=?,last_scan_job_id=?,last_scanned_at=CURRENT_TIMESTAMP,
                           updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                        tuple(int(value or 0) for value in stats) + (job_id, project_id))

    def refresh_project_stats(self, project_id: int, job_id: int | None = None) -> None:
        """Recalculate aggregates without marking any unselected project media unavailable."""
        with self.transaction() as con:
            stats = con.execute("""SELECT COUNT(*),COALESCE(SUM(m.file_size),0),
                SUM(CASE WHEN m.media_type='image' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.media_type='video' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.media_type='animated' THEN 1 ELSE 0 END),
                SUM(CASE WHEN m.scan_status='error' THEN 1 ELSE 0 END)
                FROM scan_project_media pm JOIN media_item m ON m.id=pm.media_id
                WHERE pm.project_id=? AND pm.is_available=1 AND m.is_available=1""", (project_id,)).fetchone()
            con.execute("""UPDATE scan_project SET total_count=?,total_bytes=?,image_count=?,video_count=?,
                animated_count=?,unreadable_count=?,last_scan_job_id=COALESCE(?,last_scan_job_id),
                last_scanned_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                tuple(int(value or 0) for value in stats) + (job_id, project_id))

    def create_incremental_batch(self, project_id: int, mode: str, roots: list[Path]) -> int:
        with self.transaction() as con:
            cursor = con.execute("""INSERT INTO project_incremental_batch(project_id,mode,status,roots_json)
                VALUES (?,?,'running',?)""", (project_id, mode, json.dumps([str(p) for p in roots], ensure_ascii=False)))
            return int(cursor.lastrowid)

    def set_incremental_batch_job(self, batch_id: int, job_id: int) -> None:
        with self.transaction() as con:
            con.execute("UPDATE project_incremental_batch SET scan_job_id=? WHERE id=?", (job_id, batch_id))

    def finish_incremental_batch(self, batch_id: int, status: str) -> None:
        with self.transaction() as con:
            totals = con.execute("""SELECT COUNT(*),COALESCE(SUM(match_count),0)
                FROM project_incremental_item WHERE batch_id=?""", (batch_id,)).fetchone()
            con.execute("""UPDATE project_incremental_batch SET status=?,total_count=?,duplicate_count=?,
                completed_at=CURRENT_TIMESTAMP WHERE id=?""", (status, int(totals[0]), int(totals[1]), batch_id))

    def add_incremental_item(self, batch_id: int, media_id: int, path: Path, status: str,
                             match_ids: list[tuple[int, int]]) -> None:
        with self.transaction() as con:
            con.execute("""INSERT OR REPLACE INTO project_incremental_item
                (batch_id,media_id,source_path,status,match_count) VALUES (?,?,?,?,?)""",
                (batch_id, media_id, str(path), status, len(match_ids)))
            con.executemany("""INSERT OR IGNORE INTO project_incremental_match
                (batch_id,duplicate_match_id,source_media_id,project_media_id) VALUES (?,?,?,?)""",
                [(batch_id, match_id, media_id, project_media_id) for match_id, project_media_id in match_ids])

    def list_incremental_batches(self, project_id: int | None = None) -> list[sqlite3.Row]:
        with self.connect() as con:
            query = """SELECT b.*,p.name project_name FROM project_incremental_batch b
                JOIN scan_project p ON p.id=b.project_id"""
            params: tuple[Any, ...] = ()
            if project_id is not None:
                query += " WHERE b.project_id=?"; params = (project_id,)
            return list(con.execute(query + " ORDER BY b.id DESC", params))

    def list_incremental_matches(self, batch_id: int, minimum_similarity: float = 0.0) -> list[sqlite3.Row]:
        with self.connect() as con:
            return list(con.execute("""SELECT x.duplicate_match_id id,d.similarity,d.similarity_level,d.duplicate_type,d.evidence,
                s.path source_path,p.path project_path,x.source_media_id,x.project_media_id
                FROM project_incremental_match x JOIN duplicate_match d ON d.id=x.duplicate_match_id
                JOIN media_item s ON s.id=x.source_media_id JOIN media_item p ON p.id=x.project_media_id
                WHERE x.batch_id=? AND (d.similarity_level='exact' OR d.similarity>=?)
                ORDER BY d.updated_at DESC,d.id DESC""", (batch_id, minimum_similarity)))

    def update_job(self, job_id: int, status: str, processed: int | None = None, failed: int | None = None, total: int | None = None) -> None:
        fields = ["status=?", "updated_at=CURRENT_TIMESTAMP"]
        values: list[Any] = [status]
        for name, value in (("processed_count", processed), ("failed_count", failed), ("total_count", total)):
            if value is not None:
                fields.append(f"{name}=?")
                values.append(value)
        if status in {"completed", "cancelled", "failed"}:
            fields.append("finished_at=CURRENT_TIMESTAMP")
        values.append(job_id)
        with self.transaction() as con:
            con.execute(f"UPDATE scan_job SET {', '.join(fields)} WHERE id=?", values)

    def set_job_phase(self, job_id: int, phase: str) -> None:
        if phase not in {"inventory", "features", "completed"}:
            raise ValueError(f"未知扫描阶段：{phase}")
        with self.transaction() as con:
            con.execute("UPDATE scan_job SET phase=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (phase, job_id))

    def add_scan_job_items(self, job_id: int, entries: Iterable[tuple[int, Path]]) -> None:
        rows = [(job_id, int(media_id), str(path)) for media_id, path in entries]
        if not rows:
            return
        with self.transaction() as con:
            con.executemany("""INSERT INTO scan_job_item(job_id,media_id,path,state)
                VALUES (?,?,?,'pending') ON CONFLICT(job_id,media_id) DO UPDATE SET
                path=excluded.path,updated_at=CURRENT_TIMESTAMP""", rows)

    def set_scan_job_items_state(self, job_id: int, media_ids: Iterable[int], state: str,
                                 error: str | None = None) -> None:
        if state not in {"pending", "processing", "completed", "error"}:
            raise ValueError(f"未知任务文件状态：{state}")
        ids = [int(value) for value in media_ids]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self.transaction() as con:
            con.execute(f"""UPDATE scan_job_item SET state=?,error_message=?,updated_at=CURRENT_TIMESTAMP
                WHERE job_id=? AND media_id IN ({placeholders})""", (state, error[:2000] if error else None,
                                                                      job_id, *ids))

    def reset_processing_scan_items(self, job_id: int | None = None) -> int:
        with self.transaction() as con:
            if job_id is None:
                cursor = con.execute("""UPDATE scan_job_item SET state='pending',updated_at=CURRENT_TIMESTAMP
                    WHERE state='processing'""")
            else:
                cursor = con.execute("""UPDATE scan_job_item SET state='pending',updated_at=CURRENT_TIMESTAMP
                    WHERE job_id=? AND state='processing'""", (job_id,))
            return cursor.rowcount

    def list_pending_scan_items(self, job_id: int) -> list[sqlite3.Row]:
        with self.connect() as con:
            return list(con.execute("""SELECT j.media_id,j.path,m.* FROM scan_job_item j
                JOIN media_item m ON m.id=j.media_id
                WHERE j.job_id=? AND j.state='pending' ORDER BY j.rowid""", (job_id,)))

    def scan_job_item_counts(self, job_id: int) -> dict[str, int]:
        with self.connect() as con:
            counts = {str(row[0]): int(row[1]) for row in con.execute(
                "SELECT state,COUNT(*) FROM scan_job_item WHERE job_id=? GROUP BY state", (job_id,))}
        return {state: counts.get(state, 0) for state in ("pending", "processing", "completed", "error")}

    def resumable_jobs(self) -> list[sqlite3.Row]:
        with self.connect() as con:
            return list(con.execute("""SELECT * FROM scan_job
                WHERE status IN ('running','paused','waiting_for_storage','retrying') ORDER BY id"""))

    def recover_interrupted_jobs(self) -> int:
        """Turn jobs left running by a terminated process into explicit paused jobs."""
        with self.transaction() as con:
            cursor = con.execute("""UPDATE scan_job SET status='paused', next_retry_at=NULL,
                updated_at=CURRENT_TIMESTAMP
                WHERE status IN ('running','waiting_for_storage','retrying','cancelling')""")
            con.execute("""UPDATE scan_project SET scan_state='paused',updated_at=CURRENT_TIMESTAMP
                           WHERE scan_state IN ('scanning','waiting_for_storage','retrying','cancelling')""")
            con.execute("""UPDATE scan_job_item SET state='pending',updated_at=CURRENT_TIMESTAMP
                           WHERE state='processing'""")
            return int(cursor.rowcount)

    def reconcile_task_states(self) -> int:
        """Repair legacy job/project contradictions without discarding resumable work."""
        with self.transaction() as con:
            # Older builds allowed Pause to rewrite a job after its scanner had
            # already completed. Its completed phase is authoritative.
            completed = con.execute("""UPDATE scan_job SET status='completed',
                finished_at=COALESCE(finished_at,CURRENT_TIMESTAMP),updated_at=CURRENT_TIMESTAMP
                WHERE status IN ('running','paused','waiting_for_storage','retrying','cancelling')
                  AND (phase='completed' OR (
                    total_count>0 AND processed_count>=total_count
                    AND NOT EXISTS (SELECT 1 FROM scan_job_item i WHERE i.job_id=scan_job.id
                        AND i.state IN ('pending','processing'))
                  ))""").rowcount
            # The project row is a projection of its current job, not an
            # independent state machine.
            con.execute("""UPDATE scan_project SET scan_state=(
                    SELECT CASE j.status
                        WHEN 'running' THEN 'scanning'
                        WHEN 'failed' THEN 'error'
                        ELSE j.status END
                    FROM scan_job j WHERE j.id=scan_project.current_job_id),
                current_scan_path=CASE WHEN (SELECT status FROM scan_job
                    WHERE id=scan_project.current_job_id) IN ('completed','cancelled','failed')
                    THEN NULL ELSE current_scan_path END,
                updated_at=CURRENT_TIMESTAMP
                WHERE current_job_id IS NOT NULL
                  AND EXISTS (SELECT 1 FROM scan_job j WHERE j.id=scan_project.current_job_id)""")
            return int(completed)

    def record_error_event(self, category: str, operation: str, exc: BaseException, *,
                           stage: str | None = None, project_id: int | None = None,
                           job_id: int | None = None, media_id: int | None = None,
                           path: Path | str | None = None,
                           destination: Path | str | None = None,
                           details: str | None = None, retryable: bool = False) -> int:
        stored_path = self._stored_error_path(project_id, path)
        full_details = details or "".join(traceback.format_exception(exc))
        with self.transaction() as con:
            cursor = con.execute("""INSERT INTO error_event
                (category,operation,stage,project_id,scan_job_id,media_id,path,destination_path,
                 error_type,message,details,retryable)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (category, operation, stage, project_id, job_id, media_id,
                 stored_path,
                 str(destination) if destination is not None else None,
                 type(exc).__name__, str(exc), full_details, int(retryable)))
            return int(cursor.lastrowid)

    def record_error(self, job_id: int | None, media_id: int | None, path: Path,
                     stage: str, exc: BaseException, project_id: int | None = None) -> None:
        # New failures are written only to error_event. scan_error remains a
        # read-only legacy table whose rows were migrated by migration 013.
        stored_path = self._stored_error_path(project_id, path)
        with self.transaction() as con:
            con.execute("""INSERT INTO error_event
                (category,operation,stage,project_id,scan_job_id,media_id,path,error_type,
                 message,details,retryable)
                VALUES ('scan','scan_file',?,?,?,?,?,?,?,?,?)""",
                (stage, project_id, job_id, media_id, stored_path, type(exc).__name__, str(exc),
                 "".join(traceback.format_exception(exc)), int(job_id is not None)))

    def _stored_error_path(self, project_id: int | None,
                           path: Path | str | None) -> str | None:
        if path is None:
            return None
        if project_id is None:
            return str(path)
        project = self.get_project(project_id)
        if project is None:
            return str(path)
        try:
            return self._relative_project_path(Path(project["path"]), Path(path))[0]
        except ValueError:
            return str(path)

    def resolve_error_event_path(self, row: sqlite3.Row | Mapping[str, Any]) -> Path | None:
        value = row["path"]
        if value is None:
            return None
        project_id = row["project_id"] if "project_id" in row.keys() else None
        candidate = Path(str(value))
        if project_id is not None and not candidate.is_absolute():
            project = self.get_project(int(project_id))
            if project is not None:
                return Path(project["path"]) / candidate
        return candidate

    def save_match(self, match: MatchResult, *, project_id: int | None = None,
                   source_job_id: int | None = None, source_kind: str | None = None,
                   batch_id: int | None = None, source_media_id: int | None = None,
                   project_media_id: int | None = None) -> int | None:
        left, right = sorted((match.left_id, match.right_id))
        with self.transaction() as con:
            ignored = con.execute("SELECT 1 FROM ignore_pair WHERE left_media_id=? AND right_media_id=?", (left, right)).fetchone()
            if ignored:
                return None
            lr, rr = match.left_range_ms, match.right_range_ms
            if left != match.left_id:
                lr, rr = rr, lr
            con.execute(
                """INSERT INTO duplicate_match(left_media_id,right_media_id,similarity,similarity_level,duplicate_type,evidence,
                left_start_ms,left_end_ms,right_start_ms,right_end_ms,coverage_ratio,time_scale_ratio,average_frame_similarity,
                local_inlier_count,local_inlier_ratio,overlap_ratio,recommendation_media_id,recommendation_reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(left_media_id,right_media_id) DO UPDATE SET similarity=excluded.similarity,
                similarity_level=excluded.similarity_level,duplicate_type=excluded.duplicate_type,evidence=excluded.evidence,
                left_start_ms=excluded.left_start_ms,left_end_ms=excluded.left_end_ms,right_start_ms=excluded.right_start_ms,
                right_end_ms=excluded.right_end_ms,coverage_ratio=excluded.coverage_ratio,time_scale_ratio=excluded.time_scale_ratio,
                average_frame_similarity=excluded.average_frame_similarity,local_inlier_count=excluded.local_inlier_count,
                local_inlier_ratio=excluded.local_inlier_ratio,overlap_ratio=excluded.overlap_ratio,
                recommendation_media_id=excluded.recommendation_media_id,recommendation_reason=excluded.recommendation_reason,
                updated_at=CURRENT_TIMESTAMP""",
                (left, right, match.score, match.level, match.duplicate_type, match.evidence,
                 lr[0] if lr else None, lr[1] if lr else None, rr[0] if rr else None, rr[1] if rr else None,
                 match.coverage_ratio, match.time_scale_ratio, match.average_frame_similarity,
                 match.local_inlier_count, match.local_inlier_ratio, match.overlap_ratio,
                 match.recommendation_media_id, match.recommendation_reason),
            )
            match_id = int(con.execute(
                "SELECT id FROM duplicate_match WHERE left_media_id=? AND right_media_id=?",
                (left, right)).fetchone()[0])
            if project_id is not None:
                if source_kind not in {"project_full", "project_add", "project_unexclude"}:
                    raise ValueError("项目重复结果缺少有效的扫描来源")
                con.execute("""INSERT INTO project_duplicate_match
                    (project_id,duplicate_match_id,source_job_id,source_kind)
                    VALUES (?,?,?,?) ON CONFLICT(project_id,duplicate_match_id) DO UPDATE SET
                    source_job_id=excluded.source_job_id,source_kind=excluded.source_kind,
                    updated_at=CURRENT_TIMESTAMP""",
                    (project_id, match_id, source_job_id, source_kind))
            if batch_id is not None:
                if source_media_id is None or project_media_id is None:
                    raise ValueError("增量批次重复结果缺少媒体归属")
                con.execute("""INSERT OR IGNORE INTO project_incremental_match
                    (batch_id,duplicate_match_id,source_media_id,project_media_id)
                    VALUES (?,?,?,?)""",
                    (batch_id, match_id, source_media_id, project_media_id))
            return match_id

    def save_media_quality(self, media_id: int, **values: Any) -> None:
        allowed = {"sharpness", "compression_score", "black_border_ratio", "watermark_score", "has_audio", "reencode_score", "is_corrupt"}
        data = {key: value for key, value in values.items() if key in allowed}
        defaults = {"sharpness": None, "compression_score": None, "black_border_ratio": 0.0,
                    "watermark_score": 0.0, "has_audio": None, "reencode_score": None, "is_corrupt": 0}
        defaults.update(data)
        with self.transaction() as con:
            con.execute("""INSERT INTO media_quality(media_id,sharpness,compression_score,black_border_ratio,watermark_score,
                has_audio,reencode_score,is_corrupt) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET
                sharpness=excluded.sharpness,compression_score=excluded.compression_score,
                black_border_ratio=excluded.black_border_ratio,watermark_score=MAX(media_quality.watermark_score,excluded.watermark_score),
                has_audio=excluded.has_audio,reencode_score=excluded.reencode_score,is_corrupt=excluded.is_corrupt,
                updated_at=CURRENT_TIMESTAMP""", (media_id, defaults["sharpness"], defaults["compression_score"],
                defaults["black_border_ratio"], defaults["watermark_score"], defaults["has_audio"],
                defaults["reencode_score"], defaults["is_corrupt"]))

    def record_audit(self, action: str, source: Path, destination: Path | None, success: bool,
                     error: str | BaseException | None = None,
                     quarantine_item_id: int | None = None) -> None:
        error_message = str(error) if error is not None else None
        error_type = type(error).__name__ if isinstance(error, BaseException) else "OperationError"
        details = ("".join(traceback.format_exception(error))
                   if isinstance(error, BaseException) else error_message)
        with self.transaction() as con:
            con.execute("""INSERT INTO file_audit_log(action,source_path,destination_path,success,error_message,quarantine_item_id)
                           VALUES (?,?,?,?,?,?)""", (action, str(source), str(destination) if destination else None,
                           int(success), error_message, quarantine_item_id))
            if not success:
                con.execute("""INSERT INTO error_event
                    (category,operation,stage,path,destination_path,error_type,message,retryable)
                    VALUES ('file_operation',?,'operation',?,?,?, ?,0)""",
                    (action, str(source), str(destination) if destination else None,
                     error_type, error_message or "文件操作失败"))
                con.execute("UPDATE error_event SET details=? WHERE id=last_insert_rowid()",
                            (details,))

    def list_quarantine(self) -> list[sqlite3.Row]:
        with self.connect() as con:
            return list(con.execute("SELECT * FROM quarantine_item ORDER BY operation_at DESC,id DESC"))

    def get_quarantine(self, item_id: int) -> sqlite3.Row | None:
        with self.connect() as con:
            return con.execute("SELECT * FROM quarantine_item WHERE id=?", (item_id,)).fetchone()

    def get_match(self, match_id: int) -> sqlite3.Row | None:
        with self.connect() as con:
            return con.execute("""SELECT d.*,l.path left_path,l.media_type left_type,l.width left_width,l.height left_height,
                l.duration_ms left_duration,l.fps left_fps,l.bitrate left_bitrate,l.codec left_codec,
                r.path right_path,r.media_type right_type,r.width right_width,r.height right_height,
                r.duration_ms right_duration,r.fps right_fps,r.bitrate right_bitrate,r.codec right_codec
                FROM duplicate_match d JOIN media_item l ON l.id=d.left_media_id JOIN media_item r ON r.id=d.right_media_id
                WHERE d.id=?""", (match_id,)).fetchone()

    def get_match_media_targets(self, match_ids: list[int], side: str) -> tuple[int, set[int]]:
        """Return matched record count and unique media IDs for one side.

        The UI uses this read-only summary before asking for confirmation.  Chunking
        keeps the query below SQLite's host-parameter limit for large selections.
        """
        unique_ids = list(dict.fromkeys(int(match_id) for match_id in match_ids))
        if not unique_ids:
            return 0, set()
        column = "left_media_id" if side.upper() == "A" else "right_media_id"
        record_count = 0
        media_ids: set[int] = set()
        with self.connect() as con:
            for start in range(0, len(unique_ids), 500):
                chunk = unique_ids[start:start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = con.execute(
                    f"SELECT {column} AS media_id FROM duplicate_match WHERE id IN ({placeholders})",
                    chunk,
                ).fetchall()
                record_count += len(rows)
                media_ids.update(int(row["media_id"]) for row in rows)
        return record_count, media_ids

    def delete_match(self, match_id: int) -> bool:
        """Delete one duplicate decision record without touching either media file."""
        with self.transaction() as con:
            cursor = con.execute("DELETE FROM duplicate_match WHERE id=?", (match_id,))
            return cursor.rowcount > 0

    def clear_matches(self) -> int:
        """Delete all duplicate decision records without touching media or ignore rules."""
        with self.transaction() as con:
            count = int(con.execute("SELECT COUNT(*) FROM duplicate_match").fetchone()[0])
            con.execute("DELETE FROM duplicate_match")
            return count

    @staticmethod
    def _duplicate_media_filter(media_type: str) -> str:
        if media_type == "all":
            return ""
        if media_type == "video":
            return " AND (l.media_type='video' OR r.media_type='video')"
        if media_type == "image":
            return " AND l.media_type IN ('image','animated') AND r.media_type IN ('image','animated')"
        raise ValueError("重复结果媒体类型必须是 all、image 或 video")

    def list_matches(self, limit: int = 500, minimum_similarity: float = 0.0,
                     media_type: str = "all") -> list[sqlite3.Row]:
        media_filter = self._duplicate_media_filter(media_type)
        with self.connect() as con:
            return list(con.execute(
                """SELECT d.*, l.path left_path, l.file_size left_size, l.width left_width, l.height left_height,
                l.duration_ms left_duration,l.media_type left_type,
                r.path right_path,r.file_size right_size,r.width right_width,
                r.height right_height,r.duration_ms right_duration,r.media_type right_type FROM duplicate_match d
                JOIN media_item l ON l.id=d.left_media_id JOIN media_item r ON r.id=d.right_media_id
                WHERE (d.similarity_level='exact' OR d.similarity>=?)""" + media_filter +
                " ORDER BY d.updated_at DESC,d.id DESC LIMIT ?", (minimum_similarity, limit)))

    @staticmethod
    def _duplicate_scope_join(scope_type: str) -> str:
        if scope_type == "project":
            return "JOIN project_duplicate_match scope ON scope.duplicate_match_id=d.id AND scope.project_id=?"
        if scope_type == "batch":
            return "JOIN project_incremental_match scope ON scope.duplicate_match_id=d.id AND scope.batch_id=?"
        raise ValueError("重复结果范围必须是 project 或 batch")

    @staticmethod
    def _duplicate_location_sql(scope_type: str) -> tuple[str, str, str]:
        if scope_type == "project":
            joins = """JOIN scan_project location_project ON location_project.id=scope.project_id
                LEFT JOIN scan_project_media location_left ON location_left.project_id=scope.project_id
                    AND location_left.media_id=d.left_media_id
                LEFT JOIN scan_project_media location_right ON location_right.project_id=scope.project_id
                    AND location_right.media_id=d.right_media_id"""
        elif scope_type == "batch":
            joins = """JOIN project_incremental_batch location_batch ON location_batch.id=scope.batch_id
                JOIN scan_project location_project ON location_project.id=location_batch.project_id
                LEFT JOIN scan_project_media location_left ON location_left.project_id=location_batch.project_id
                    AND location_left.media_id=d.left_media_id
                LEFT JOIN scan_project_media location_right ON location_right.project_id=location_batch.project_id
                    AND location_right.media_id=d.right_media_id"""
        else:
            raise ValueError("duplicate scope must be project or batch")
        left = "COALESCE(project_path(location_project.path,location_left.relative_path),l.path)"
        right = "COALESCE(project_path(location_project.path,location_right.relative_path),r.path)"
        return joins, left, right

    def list_duplicate_scopes(self, minimum_similarity: float = 0.0) -> dict[str, list[sqlite3.Row]]:
        with self.connect() as con:
            projects = list(con.execute("""SELECT p.id,p.name,p.path,
                COUNT(CASE WHEN d.similarity_level='exact' OR d.similarity>=? THEN 1 END) total_count,
                MAX(d.updated_at) newest_at
                FROM scan_project p
                LEFT JOIN project_duplicate_match s ON s.project_id=p.id
                LEFT JOIN duplicate_match d ON d.id=s.duplicate_match_id
                GROUP BY p.id ORDER BY p.name COLLATE NOCASE""", (minimum_similarity,)))
            batches = list(con.execute("""SELECT b.id,b.project_id,b.status,b.created_at,b.completed_at,
                p.name project_name,
                COUNT(CASE WHEN d.similarity_level='exact' OR d.similarity>=? THEN 1 END) total_count,
                MAX(d.updated_at) newest_at
                FROM project_incremental_batch b JOIN scan_project p ON p.id=b.project_id
                LEFT JOIN project_incremental_match s ON s.batch_id=b.id
                LEFT JOIN duplicate_match d ON d.id=s.duplicate_match_id
                WHERE b.mode='compare' GROUP BY b.id ORDER BY b.id DESC""", (minimum_similarity,)))
        return {"projects": projects, "batches": batches}

    def scoped_match_page(self, scope_type: str, scope_id: int, minimum_similarity: float,
                          limit: int, snapshot: str | None = None,
                          cursor: tuple[str, int] | None = None,
                          media_type: str = "all") -> tuple[list[sqlite3.Row], int, str]:
        join = self._duplicate_scope_join(scope_type)
        media_filter = self._duplicate_media_filter(media_type)
        limit = max(1, min(int(limit), 1000))
        with self.connect() as con:
            snapshot = snapshot or str(con.execute(
                "SELECT strftime('%Y-%m-%d %H:%M:%f','now')").fetchone()[0])
            base = f"""FROM duplicate_match d {join}
                JOIN media_item l ON l.id=d.left_media_id
                JOIN media_item r ON r.id=d.right_media_id
                WHERE d.updated_at<=? AND (d.similarity_level='exact' OR d.similarity>=?)""" + media_filter
            params: list[Any] = [scope_id, snapshot, minimum_similarity]
            total = int(con.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
            cursor_sql = ""
            if cursor is not None:
                cursor_sql = " AND (d.updated_at<? OR (d.updated_at=? AND d.id<?))"
                params.extend((cursor[0], cursor[0], cursor[1]))
            rows = list(con.execute("""SELECT d.*,l.path left_path,l.file_size left_size,
                l.width left_width,l.height left_height,l.duration_ms left_duration,l.media_type left_type,
                r.path right_path,r.file_size right_size,r.width right_width,
                r.height right_height,r.duration_ms right_duration,r.media_type right_type """ + base + cursor_sql +
                " ORDER BY d.updated_at DESC,d.id DESC LIMIT ?", (*params, limit)))
        return rows, total, snapshot

    def scoped_folder_group_page(self, scope_type: str, scope_id: int, minimum_similarity: float,
                                 limit: int, snapshot: str | None = None,
                                 cursor: tuple[str, str, str] | None = None,
                                 media_type: str = "all"
                                 ) -> tuple[list[sqlite3.Row], int, str]:
        join = self._duplicate_scope_join(scope_type)
        location_joins, left_path, right_path = self._duplicate_location_sql(scope_type)
        media_filter = self._duplicate_media_filter(media_type)
        limit = max(1, min(int(limit), 1000))
        with self.connect() as con:
            snapshot = snapshot or str(con.execute(
                "SELECT strftime('%Y-%m-%d %H:%M:%f','now')").fetchone()[0])
            scoped = f"""SELECT d.id,d.similarity,d.similarity_level,d.updated_at,
                CASE WHEN l.media_type='video' OR r.media_type='video' THEN 'video' ELSE 'image' END media_type,
                parent_folder({left_path}) raw_left,parent_folder({right_path}) raw_right
                FROM duplicate_match d {join}
                JOIN media_item l ON l.id=d.left_media_id
                JOIN media_item r ON r.id=d.right_media_id
                {location_joins}
                WHERE d.updated_at<=? AND (d.similarity_level='exact' OR d.similarity>=?)""" + media_filter
            canonical = """SELECT *,CASE WHEN raw_left<=raw_right THEN raw_left ELSE raw_right END left_folder,
                CASE WHEN raw_left<=raw_right THEN raw_right ELSE raw_left END right_folder FROM scoped"""
            grouped = """SELECT left_folder,right_folder,COUNT(*) item_count,MAX(similarity) highest_similarity,
                MAX(updated_at) newest_at,GROUP_CONCAT(DISTINCT similarity_level) levels,
                GROUP_CONCAT(DISTINCT media_type) media_types
                FROM canonical GROUP BY left_folder,right_folder"""
            params: list[Any] = [scope_id, snapshot, minimum_similarity]
            ctes = f"WITH scoped AS ({scoped}),canonical AS ({canonical}),groups AS ({grouped}) "
            total = int(con.execute(ctes + "SELECT COUNT(*) FROM groups", params).fetchone()[0])
            cursor_sql = ""
            if cursor is not None:
                cursor_sql = """ WHERE newest_at<? OR (newest_at=? AND
                    (left_folder>? OR (left_folder=? AND right_folder>?)))"""
                params.extend((cursor[0], cursor[0], cursor[1], cursor[1], cursor[2]))
            rows = list(con.execute(ctes + "SELECT * FROM groups" + cursor_sql +
                                    " ORDER BY newest_at DESC,left_folder,right_folder LIMIT ?",
                                    (*params, limit)))
        return rows, total, snapshot

    def scoped_folder_match_ids(self, scope_type: str, scope_id: int,
                                minimum_similarity: float, left_folder: str,
                                right_folder: str, media_type: str = "all") -> list[int]:
        join = self._duplicate_scope_join(scope_type)
        location_joins, left_path, right_path = self._duplicate_location_sql(scope_type)
        media_filter = self._duplicate_media_filter(media_type)
        with self.connect() as con:
            rows = con.execute(f"""SELECT d.id FROM duplicate_match d {join}
                JOIN media_item l ON l.id=d.left_media_id JOIN media_item r ON r.id=d.right_media_id
                {location_joins}
                WHERE (d.similarity_level='exact' OR d.similarity>=?) AND
                ((parent_folder({left_path})=? AND parent_folder({right_path})=?) OR
                 (parent_folder({left_path})=? AND parent_folder({right_path})=?))""" + media_filter + """
                ORDER BY d.updated_at DESC,d.id DESC""",
                (scope_id, minimum_similarity, left_folder, right_folder,
                 right_folder, left_folder)).fetchall()
        return [int(row[0]) for row in rows]

    def scoped_folder_match_page(self, scope_type: str, scope_id: int,
                                 minimum_similarity: float, left_folder: str,
                                 right_folder: str, limit: int,
                                 snapshot: str | None = None,
                                 cursor: tuple[str, int] | None = None,
                                 media_type: str = "all"
                                 ) -> tuple[list[sqlite3.Row], int, str]:
        join = self._duplicate_scope_join(scope_type)
        location_joins, left_path, right_path = self._duplicate_location_sql(scope_type)
        media_filter = self._duplicate_media_filter(media_type)
        limit = max(1, min(int(limit), 1000))
        with self.connect() as con:
            snapshot = snapshot or str(con.execute(
                "SELECT strftime('%Y-%m-%d %H:%M:%f','now')").fetchone()[0])
            base = f"""FROM duplicate_match d {join}
                JOIN media_item l ON l.id=d.left_media_id
                JOIN media_item r ON r.id=d.right_media_id
                {location_joins}
                WHERE d.updated_at<=? AND (d.similarity_level='exact' OR d.similarity>=?) AND
                ((parent_folder({left_path})=? AND parent_folder({right_path})=?) OR
                 (parent_folder({left_path})=? AND parent_folder({right_path})=?))""" + media_filter
            params: list[Any] = [scope_id, snapshot, minimum_similarity, left_folder,
                                 right_folder, right_folder, left_folder]
            total = int(con.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
            cursor_sql = ""
            if cursor is not None:
                cursor_sql = " AND (d.updated_at<? OR (d.updated_at=? AND d.id<?))"
                params.extend((cursor[0], cursor[0], cursor[1]))
            rows = list(con.execute("""SELECT d.*,l.path left_path,l.file_size left_size,
                l.width left_width,l.height left_height,l.duration_ms left_duration,l.media_type left_type,
                r.path right_path,r.file_size right_size,r.width right_width,
                r.height right_height,r.duration_ms right_duration,r.media_type right_type """ + base + cursor_sql +
                " ORDER BY d.updated_at DESC,d.id DESC LIMIT ?", (*params, limit)))
        return rows, total, snapshot

    def clear_duplicate_scope(self, scope_type: str, scope_id: int) -> tuple[int, int]:
        with self.transaction() as con:
            if scope_type == "project":
                cursor = con.execute("DELETE FROM project_duplicate_match WHERE project_id=?", (scope_id,))
            elif scope_type == "batch":
                cursor = con.execute("DELETE FROM project_incremental_match WHERE batch_id=?", (scope_id,))
                con.execute("UPDATE project_incremental_batch SET duplicate_count=0 WHERE id=?", (scope_id,))
            else:
                raise ValueError("重复结果范围必须是 project 或 batch")
            unlinked = int(cursor.rowcount)
            orphaned = int(con.execute("""SELECT COUNT(*) FROM duplicate_match d
                WHERE NOT EXISTS (SELECT 1 FROM project_duplicate_match p WHERE p.duplicate_match_id=d.id)
                  AND NOT EXISTS (SELECT 1 FROM project_incremental_match b WHERE b.duplicate_match_id=d.id)""").fetchone()[0])
            con.execute("""DELETE FROM duplicate_match WHERE id IN (
                SELECT d.id FROM duplicate_match d
                WHERE NOT EXISTS (SELECT 1 FROM project_duplicate_match p WHERE p.duplicate_match_id=d.id)
                  AND NOT EXISTS (SELECT 1 FROM project_incremental_match b WHERE b.duplicate_match_id=d.id))""")
        return unlinked, orphaned

    def delete_scan_error(self, error_id: int) -> bool:
        with self.transaction() as con:
            return con.execute("DELETE FROM scan_error WHERE id=?", (error_id,)).rowcount > 0

    def clear_scan_errors(self) -> int:
        with self.transaction() as con:
            count = int(con.execute("SELECT COUNT(*) FROM scan_error").fetchone()[0])
            con.execute("DELETE FROM scan_error")
            return count

    def delete_error_event(self, error_id: int) -> bool:
        with self.transaction() as con:
            return con.execute("DELETE FROM error_event WHERE id=?", (error_id,)).rowcount > 0

    def clear_resolved_error_events(self) -> int:
        with self.transaction() as con:
            count = int(con.execute(
                "SELECT COUNT(*) FROM error_event WHERE resolved=1").fetchone()[0])
            con.execute("DELETE FROM error_event WHERE resolved=1")
            return count

    def list_error_events(self, limit: int = 500, *, category: str | None = None,
                          resolved: bool | None = False, project_id: int | None = None,
                          job_id: int | None = None) -> list[sqlite3.Row]:
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            clauses.append("category=?"); params.append(category)
        if resolved is not None:
            clauses.append("resolved=?"); params.append(int(resolved))
        if project_id is not None:
            clauses.append("project_id=?"); params.append(project_id)
        if job_id is not None:
            clauses.append("scan_job_id=?"); params.append(job_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connect() as con:
            return list(con.execute("SELECT * FROM error_event" + where +
                                    " ORDER BY created_at DESC,id DESC LIMIT ?",
                                    (*params, min(max(1, limit), 2000))))

    def set_error_resolved(self, error_id: int, resolved: bool = True) -> bool:
        with self.transaction() as con:
            return con.execute("""UPDATE error_event SET resolved=?,updated_at=CURRENT_TIMESTAMP
                WHERE id=?""", (int(resolved), error_id)).rowcount > 0

    def increment_error_retry(self, error_id: int, exc: BaseException | None = None) -> None:
        with self.transaction() as con:
            if exc is None:
                con.execute("""UPDATE error_event SET retry_count=retry_count+1,
                    last_occurred_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (error_id,))
            else:
                con.execute("""UPDATE error_event SET retry_count=retry_count+1,
                    error_type=?,message=?,details=?,last_occurred_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                    (type(exc).__name__, str(exc), "".join(traceback.format_exception(exc)), error_id))
