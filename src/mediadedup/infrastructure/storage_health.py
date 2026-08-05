from __future__ import annotations

import errno
import multiprocessing
import os
import queue
import time
import threading
from pathlib import Path

from mediadedup.domain.storage import StorageProbe, StorageState


def _probe_path_worker(path_text: str, output: multiprocessing.Queue) -> None:
    started = time.monotonic()
    try:
        path = Path(path_text)
        exists = path.exists()
        if not exists:
            output.put(("missing", False, False, None, int((time.monotonic() - started) * 1000)))
            return
        if not path.is_dir():
            output.put(("unreadable", True, False, "媒体根路径不是目录", 0))
            return
        with os.scandir(path) as entries:
            next(entries, None)
        output.put(("available", True, True, None, int((time.monotonic() - started) * 1000)))
    except PermissionError as exc:
        output.put(("permission", True, False, str(exc), int((time.monotonic() - started) * 1000)))
    except OSError as exc:
        output.put(("oserror", True, False, f"{exc.errno}:{exc}", int((time.monotonic() - started) * 1000)))


class StorageHealthService:
    def __init__(self, timeout_seconds: float = 5.0) -> None:
        self.timeout_seconds = max(0.1, float(timeout_seconds))
        self._cache: dict[str, tuple[float, StorageProbe]] = {}
        self._cache_lock = threading.Lock()

    def probe_cached(self, path: Path | None, max_age_seconds: float = 5.0) -> StorageProbe:
        key = str(path or "")
        now = time.monotonic()
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached and now - cached[0] <= max_age_seconds:
                return cached[1]
        result = self.probe(path)
        with self._cache_lock:
            self._cache[key] = (now, result)
        return result

    def probe(self, path: Path | None) -> StorageProbe:
        if path is None or not str(path).strip():
            return StorageProbe(None, StorageState.NOT_CONFIGURED, False, False, False)
        path = Path(path)
        context = multiprocessing.get_context("spawn" if os.name == "nt" else "fork")
        output = context.Queue(maxsize=1)
        process = context.Process(target=_probe_path_worker, args=(str(path), output), daemon=True)
        started = time.monotonic()
        process.start()
        process.join(self.timeout_seconds)
        if process.is_alive():
            process.terminate()
            process.join(1)
            return StorageProbe(path, StorageState.READ_TIMEOUT, True, True, False,
                                int((time.monotonic() - started) * 1000), "读取媒体根目录超时")
        try:
            kind, exists, readable, error, latency = output.get_nowait()
        except queue.Empty:
            return StorageProbe(path, StorageState.STORAGE_OFFLINE, True, False, False,
                                int((time.monotonic() - started) * 1000), "存储探测进程异常结束")
        if kind == "available":
            state = StorageState.AVAILABLE
        elif kind == "missing":
            state = self._missing_state(path)
        elif kind == "permission":
            state = StorageState.PERMISSION_DENIED
        elif kind == "unreadable":
            state = StorageState.ROOT_UNREADABLE
        else:
            code = int(str(error).split(":", 1)[0]) if str(error).split(":", 1)[0].isdigit() else None
            state = self._os_error_state(code)
        return StorageProbe(path, state, True, bool(exists), bool(readable), int(latency), error)

    @staticmethod
    def _missing_state(path: Path) -> StorageState:
        text = str(path)
        if text.startswith(("\\\\", "//")):
            return StorageState.STORAGE_OFFLINE
        if os.name == "nt" and path.drive and not Path(path.drive + "\\").exists():
            return StorageState.STORAGE_OFFLINE
        return StorageState.ROOT_MISSING

    @staticmethod
    def _os_error_state(code: int | None) -> StorageState:
        if code in {errno.EACCES, errno.EPERM}:
            return StorageState.PERMISSION_DENIED
        if code in {errno.ESTALE}:
            return StorageState.STALE_MOUNT
        if code in {errno.ETIMEDOUT}:
            return StorageState.READ_TIMEOUT
        if code in {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENODEV, errno.ENXIO}:
            return StorageState.STORAGE_OFFLINE
        return StorageState.ROOT_UNREADABLE
