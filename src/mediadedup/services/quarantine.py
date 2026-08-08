from __future__ import annotations

import shutil
from pathlib import Path

from mediadedup.db import Database
from mediadedup.platform import normalize_path


def collision_safe_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = Path(filename).stem, Path(filename).suffix
    counter = 1
    while True:
        candidate = directory / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


class QuarantineService:
    def __init__(self, database: Database, directory: Path) -> None:
        self.db = database
        self.directory = Path(directory)

    def quarantine(self, source: Path, media_id: int | None = None) -> int:
        source = Path(source)
        if not source.is_file():
            error = FileNotFoundError(source)
            self.db.record_audit("quarantine", source, None, False, error)
            raise error
        target = self.directory / source.name
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = collision_safe_path(self.directory, source.name)
            shutil.move(str(source), str(target))
            with self.db.transaction() as con:
                cursor = con.execute("""INSERT INTO quarantine_item(media_id,original_path,quarantine_path,status)
                                       VALUES (?,?,?,'quarantined')""", (media_id, str(source), str(target)))
                item_id = int(cursor.lastrowid)
                if media_id is not None:
                    con.execute("UPDATE media_item SET is_available=0,updated_at=CURRENT_TIMESTAMP WHERE id=?", (media_id,))
            self.db.record_audit("quarantine", source, target, True, quarantine_item_id=item_id)
            return item_id
        except Exception as exc:
            if target.exists() and not source.exists():
                try:
                    source.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(target), str(source))
                except OSError:
                    pass
            self.db.record_audit("quarantine", source, target, False, exc)
            raise

    def restore(self, item_id: int) -> Path:
        row = self.db.get_quarantine(item_id)
        if not row or row["status"] != "quarantined":
            raise ValueError("隔离记录不存在或已经恢复")
        source = Path(row["quarantine_path"])
        if not source.is_file():
            error = FileNotFoundError(source)
            with self.db.transaction() as con:
                con.execute("UPDATE quarantine_item SET status='missing',note='隔离文件缺失' WHERE id=?", (item_id,))
            self.db.record_audit("restore", source, Path(row["original_path"]), False, error, item_id)
            raise error
        original = (self.db.resolve_media_path(int(row["media_id"]))
                    if row["media_id"] is not None else Path(row["original_path"]))
        target = original
        try:
            original.parent.mkdir(parents=True, exist_ok=True)
            target = collision_safe_path(original.parent, original.name)
            shutil.move(str(source), str(target))
            with self.db.transaction() as con:
                con.execute("""UPDATE quarantine_item SET status='restored',restored_at=CURRENT_TIMESTAMP,note=? WHERE id=?""",
                            ("原路径冲突，使用安全恢复名称" if target != original else None, item_id))
                if row["media_id"] is not None:
                    con.execute("""UPDATE media_item SET path=?,normalized_path=?,is_available=1,updated_at=CURRENT_TIMESTAMP
                                   WHERE id=?""", (str(target), normalize_path(target), row["media_id"]))
            self.db.record_audit("restore", source, target, True, quarantine_item_id=item_id)
            return target
        except Exception as exc:
            self.db.record_audit("restore", source, target, False, exc, item_id)
            raise
