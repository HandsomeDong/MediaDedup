from __future__ import annotations

from pathlib import Path
import os
import json

from mediadedup.application import ApplicationServices
from mediadedup.config import AppConfig
from mediadedup.db import Database
from mediadedup.infrastructure.data_location import BootstrapConfig, DataLayout
from mediadedup.logging_setup import configure_logging


def create_services(*, bootstrap_path: Path | None = None, data_root: Path | None = None) -> ApplicationServices:
    bootstrap = BootstrapConfig.load(bootstrap_path)
    if data_root is not None:
        bootstrap.data_root = Path(data_root).expanduser().resolve()
        bootstrap.save()
    elif not bootstrap.path or not bootstrap.path.exists():
        bootstrap.save()
    layout = DataLayout.at(bootstrap.data_root)
    layout.ensure()
    config = AppConfig.load(layout.config)
    container_roots = os.environ.get("MEDIADEDUP_MEDIA_ROOTS")
    if container_roots and not config.storage.media_browse_roots:
        config.storage.media_browse_roots = [item.strip() for item in container_roots.split("|") if item.strip()]
    incremental_roots = os.environ.get("MEDIADEDUP_INCREMENTAL_ROOTS")
    if incremental_roots and not config.storage.incremental_browse_roots:
        config.storage.incremental_browse_roots = [
            item.strip() for item in incremental_roots.split("|") if item.strip()
        ]
    client_mappings = os.environ.get("MEDIADEDUP_WINDOWS_PATH_MAPPINGS")
    if client_mappings and not config.storage.windows_path_mappings:
        parsed = json.loads(client_mappings)
        if not isinstance(parsed, dict):
            raise ValueError("MEDIADEDUP_WINDOWS_PATH_MAPPINGS must be a JSON object")
        config.storage.windows_path_mappings = {
            str(server): str(client) for server, client in parsed.items()
        }
    config.database_path = layout.database
    config.thumbnail.cache_dir = layout.thumbnails
    config.quarantine.directory = layout.root / "quarantine"
    configure_logging(layout.logs, config.privacy.hide_paths_in_logs)
    database = Database(layout.database)
    database.migrate()
    database.recover_interrupted_jobs()
    database.reconcile_task_states()
    return ApplicationServices(database, config, bootstrap, layout)
