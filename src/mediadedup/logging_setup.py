from __future__ import annotations

import hashlib
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


class PathPrivacyFilter(logging.Filter):
    def __init__(self, hide_paths: bool = False) -> None:
        super().__init__()
        self.hide_paths = hide_paths

    def filter(self, record: logging.LogRecord) -> bool:
        if self.hide_paths and hasattr(record, "media_path"):
            raw = str(record.media_path)
            record.media_path = f"<path:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:12]}>"
        return True


def configure_logging(log_dir: Path, hide_paths: bool = False) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "mediadedup.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(PathPrivacyFilter(hide_paths))
    root = logging.getLogger("mediadedup")
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(handler)

