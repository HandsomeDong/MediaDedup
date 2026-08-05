from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from mediadedup.config import AppConfig
from mediadedup.db import Database


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.migrate()
    yield db
    db.close()


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    value = AppConfig()
    value.database_path = tmp_path / "test.db"
    value.thumbnail.cache_dir = tmp_path / "thumbs"
    value.scan.image_workers = 2
    value.scan.video_workers = 1
    value.matching.display_similarity_threshold = 0.55
    # Existing matching tests intentionally place fixtures in one temp directory.
    value.matching.compare_same_directory_files = True
    return value


@pytest.fixture
def source_image(tmp_path: Path) -> Path:
    path = tmp_path / "原始 图片.png"
    image = Image.new("RGB", (640, 420), "#1d3150")
    draw = ImageDraw.Draw(image)
    draw.rectangle((45, 40, 590, 370), fill="#e9b44c", outline="#ffffff", width=8)
    draw.ellipse((130, 80, 390, 340), fill="#5bc0be", outline="#172a3a", width=12)
    draw.polygon([(420, 310), (550, 100), (600, 330)], fill="#d1495b")
    draw.text((55, 375), "MediaDedup 2026", fill="white")
    image.save(path)
    return path


def make_video(path: Path, duration: float = 4, start: float | None = None, source: Path | None = None,
               size: str = "320x240") -> None:
    if source:
        command = ["ffmpeg", "-y", "-v", "error"]
        if start is not None: command += ["-ss", str(start)]
        command += ["-i", str(source), "-t", str(duration), "-vf", f"scale={size.replace('x', ':')}",
                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28", str(path)]
    else:
        command = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                   f"testsrc2=size={size}:rate=12:duration={duration}", "-c:v", "libx264",
                   "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
