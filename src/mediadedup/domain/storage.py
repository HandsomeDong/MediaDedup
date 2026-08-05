from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class StorageState(str, Enum):
    NOT_CONFIGURED = "not_configured"
    AVAILABLE = "available"
    ROOT_MISSING = "root_missing"
    ROOT_UNREADABLE = "root_unreadable"
    PERMISSION_DENIED = "permission_denied"
    STORAGE_OFFLINE = "storage_offline"
    READ_TIMEOUT = "read_timeout"
    STALE_MOUNT = "stale_mount"

    @property
    def retryable(self) -> bool:
        return self in {
            StorageState.ROOT_MISSING,
            StorageState.ROOT_UNREADABLE,
            StorageState.STORAGE_OFFLINE,
            StorageState.READ_TIMEOUT,
            StorageState.STALE_MOUNT,
        }


@dataclass(frozen=True, slots=True)
class StorageProbe:
    path: Path | None
    state: StorageState
    configured: bool
    exists: bool
    readable: bool
    latency_ms: int = 0
    error: str | None = None


class StorageUnavailable(RuntimeError):
    def __init__(self, probe: StorageProbe) -> None:
        self.probe = probe
        super().__init__(probe.error or f"存储当前不可用：{probe.state.value}")
