from __future__ import annotations

import sys

from mediadedup.config import AppConfig, app_data_dir
from mediadedup.db import Database
from mediadedup.logging_setup import configure_logging


def main() -> int:
    config = AppConfig.load()
    configure_logging(app_data_dir() / "logs", config.privacy.hide_paths_in_logs)
    database = Database(config.database_path)
    database.migrate()
    database.recover_interrupted_jobs()
    from mediadedup.ui.tk_main_window import MainWindow

    window = MainWindow(database, config)
    window.mainloop()
    return 0
