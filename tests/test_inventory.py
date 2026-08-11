from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from mediadedup.models import MediaType
from mediadedup.services.inventory import (SQLITE_INTEGER_MAX, enumerate_files, inspect_file,
                                           quick_inventory, sqlite_integer)


def test_inventory_counts_and_unreadable(source_image: Path, tmp_path: Path) -> None:
    broken = tmp_path / "broken.jpg"; broken.write_bytes(b"broken")
    unsupported = tmp_path / "note.xyz"; unsupported.write_text("x", encoding="utf-8")
    summary = quick_inventory([tmp_path])
    assert summary.image_count == 2
    assert summary.unsupported_count == 1
    assert summary.unreadable_count == 1
    assert summary.estimated_feature_bytes > 0


def test_missing_file_is_unreadable(tmp_path: Path) -> None:
    item = inspect_file(tmp_path / "moved while scanning.jpg")
    assert not item.readable and item.media_type is MediaType.IMAGE


def test_inventory_accepts_recoverable_truncated_jpeg(tmp_path: Path) -> None:
    encoded = io.BytesIO()
    Image.new("RGB", (96, 64), "#52739a").save(encoded, "JPEG", quality=90)
    path = tmp_path / "truncated.jpg"
    path.write_bytes(encoded.getvalue()[:-10])

    item = inspect_file(path)

    assert item.readable is True
    assert (item.width, item.height) == (96, 64)


def test_filesystem_integers_are_safe_for_sqlite() -> None:
    assert sqlite_integer(910_692_730_085_477_580_700) == SQLITE_INTEGER_MAX
    assert sqlite_integer(-(10 ** 30)) == -(2 ** 63)


def test_enumeration_excludes_individual_files_and_folders(tmp_path: Path) -> None:
    keep = tmp_path / "保留.jpg"; keep.write_bytes(b"keep")
    excluded_file = tmp_path / "排除.jpg"; excluded_file.write_bytes(b"skip")
    excluded_folder = tmp_path / "排除目录"; excluded_folder.mkdir()
    nested = excluded_folder / "里面.jpg"; nested.write_bytes(b"nested")
    assert list(enumerate_files([tmp_path], [excluded_file, excluded_folder])) == [keep]


def test_enumeration_always_excludes_platform_trash_directories(tmp_path: Path) -> None:
    keep = tmp_path / "保留.jpg"; keep.write_bytes(b"keep")
    for name in (".Trash-1028", ".Trash", "$RECYCLE.BIN", "#recycle"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "已删除.jpg").write_bytes(b"deleted")
    assert list(enumerate_files([tmp_path])) == [keep]
