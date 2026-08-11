from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Iterable, Iterator

from PIL import Image

from mediadedup.features.image import load_normalized_image
from mediadedup.features.video import probe_video
from mediadedup.models import InventoryItem, InventorySummary, MediaType
from mediadedup.platform import get_file_identity, normalize_path

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".avif"}
ANIMATED_EXTENSIONS = {".gif", ".apng"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".m4v", ".ts", ".mts", ".flv"}
SQLITE_INTEGER_MIN = -(2 ** 63)
SQLITE_INTEGER_MAX = 2 ** 63 - 1


def sqlite_integer(value: int) -> int:
    """Keep external filesystem integers bindable by SQLite.

    Some NAS/filesystem combinations expose timestamps outside SQLite's signed
    64-bit range.  Saturation is stable across rescans and preferable to
    aborting an otherwise healthy inventory.
    """
    return max(SQLITE_INTEGER_MIN, min(SQLITE_INTEGER_MAX, int(value)))


def _is_system_trash_directory(name: str) -> bool:
    folded = name.casefold()
    return (folded in {".trash", "$recycle.bin", "#recycle"}
            or (folded.startswith(".trash-") and folded[7:].isdigit()))


def _inside(path: Path, directory: Path) -> bool:
    try:
        return os.path.commonpath((normalize_path(path), normalize_path(directory))) == normalize_path(directory)
    except ValueError:  # Different Windows drives.
        return False


def classify(path: Path) -> MediaType:
    suffix = path.suffix.casefold()
    if suffix in ANIMATED_EXTENSIONS:
        return MediaType.ANIMATED
    if suffix in IMAGE_EXTENSIONS:
        return MediaType.IMAGE
    if suffix in VIDEO_EXTENSIONS:
        return MediaType.VIDEO
    return MediaType.UNSUPPORTED


def enumerate_files(inputs: Iterable[Path], excluded: Iterable[Path] = (), follow_symlinks: bool = False,
                    on_error: Callable[[OSError], None] | None = None) -> Iterator[Path]:
    excluded_paths = tuple(Path(path) for path in excluded)
    for entry in inputs:
        entry = Path(entry)
        if entry.is_file():
            if not any(_inside(entry, directory) for directory in excluded_paths):
                yield entry
            continue
        if not entry.is_dir():
            continue
        def raise_walk_error(error: OSError) -> None:
            if on_error is None:
                raise error
            on_error(error)

        for directory, dirs, files in os.walk(entry, followlinks=follow_symlinks, onerror=raise_walk_error):
            current = Path(directory)
            if any(_inside(current, excluded_path) for excluded_path in excluded_paths):
                dirs.clear()
                continue
            dirs[:] = [name for name in dirs
                       if not _is_system_trash_directory(name)
                       and not any(_inside(current / name, excluded_path) for excluded_path in excluded_paths)]
            for filename in files:
                path = current / filename
                if not any(_inside(path, excluded_path) for excluded_path in excluded_paths):
                    yield path


def inspect_file(path: Path) -> InventoryItem:
    media_type = classify(path)
    normalized = normalize_path(path)
    try:
        stat = path.stat()
        volume, identity = get_file_identity(path)
        item = InventoryItem(path, normalized, path.suffix.casefold(), media_type,
                             sqlite_integer(stat.st_size), sqlite_integer(stat.st_mtime_ns),
                             sqlite_integer(stat.st_ctime_ns), volume, identity)
        if media_type in {MediaType.IMAGE, MediaType.ANIMATED}:
            _rgb, item.width, item.height, _animated = load_normalized_image(path, max_side=1)
        elif media_type is MediaType.VIDEO:
            metadata = probe_video(path)
            for name in ("width", "height", "duration_ms", "fps", "bitrate", "codec"):
                setattr(item, name, metadata[name])
        else:
            with path.open("rb") as handle:
                handle.read(1)
        return item
    except (OSError, ValueError, Image.UnidentifiedImageError, EOFError, RuntimeError) as exc:
        return InventoryItem(path, normalized, path.suffix.casefold(), media_type,
                             readable=False, error=f"{type(exc).__name__}: {exc}")


def quick_inventory(inputs: Iterable[Path], excluded: Iterable[Path] = (),
                    progress: Callable[[int, InventoryItem], None] | None = None,
                    follow_symlinks: bool = False) -> InventorySummary:
    summary = InventorySummary()
    for index, path in enumerate(enumerate_files(inputs, excluded, follow_symlinks), start=1):
        item = inspect_file(path)
        summary.add(item)
        if progress:
            progress(index, item)
    return summary
