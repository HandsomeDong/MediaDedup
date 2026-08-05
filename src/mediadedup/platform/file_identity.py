from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path


def normalize_path(path: Path) -> str:
    resolved = os.path.abspath(os.path.normpath(str(path)))
    return os.path.normcase(resolved) if sys.platform == "win32" else resolved


def _windows_identity(path: Path) -> tuple[str | None, str | None]:
    FILE_READ_ATTRIBUTES = 0x80
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD), ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME), ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD), ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD), ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD), ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    handle = create_file(str(path), FILE_READ_ATTRIBUTES, FILE_SHARE_ALL, None, OPEN_EXISTING,
                         FILE_FLAG_BACKUP_SEMANTICS, None)
    if handle == INVALID_HANDLE_VALUE:
        return None, None
    try:
        info = BY_HANDLE_FILE_INFORMATION()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            return None, None
        volume = f"{info.dwVolumeSerialNumber:08x}"
        identity = f"{info.nFileIndexHigh:08x}{info.nFileIndexLow:08x}"
        return volume, identity
    finally:
        kernel32.CloseHandle(handle)


def get_file_identity(path: Path) -> tuple[str | None, str | None]:
    try:
        if sys.platform == "win32":
            return _windows_identity(path)
        stat = path.stat()
        return str(stat.st_dev), str(stat.st_ino)
    except OSError:
        return None, None

