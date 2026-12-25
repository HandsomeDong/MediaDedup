from pathlib import Path
from zipfile import ZipFile

import pytest
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]


def test_docker_image_runs_one_server_with_ffmpeg_and_healthcheck() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.11-slim" in dockerfile
    assert "ffmpeg" in dockerfile
    assert "/api/v1/health/live" in dockerfile
    assert '"--host", "0.0.0.0"' in dockerfile
    assert "--workers" not in dockerfile


def test_compose_persists_data_and_mounts_media_separately() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "MEDIADEDUP_DATA_PATH" in compose
    assert "MEDIADEDUP_MEDIA_PATH" in compose
    assert "MEDIADEDUP_INCREMENTAL_PATH" in compose
    assert "target: /var/lib/mediadedup" in compose
    assert "target: /media" in compose
    assert "target: /incoming" in compose
    assert "restart: unless-stopped" in compose
    assert "no-new-privileges:true" in compose
    assert "MEDIADEDUP_DATA_PATH:-./docker-data" not in compose
    assert "MEDIADEDUP_DATA_PATH:?" in compose
    assert "MEDIADEDUP_MEDIA_ROOTS: /media" in compose
    assert "MEDIADEDUP_INCREMENTAL_ROOTS: /incoming" in compose


def test_environment_template_covers_supported_host_examples() -> None:
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    for example in ("Synology", "Linux", "Windows", "macOS"):
        assert example in template
    assert "MEDIADEDUP_DATA_PATH=\n" in template
    assert "MEDIADEDUP_MEDIA_PATH=\n" in template
    assert "MEDIADEDUP_INCREMENTAL_PATH=\n" in template
    assert "MEDIADEDUP_MEDIA_LOCATION_MODE" not in template


def test_posix_setup_and_server_launchers_cover_first_run_configuration() -> None:
    setup = (ROOT / "setup.sh").read_text(encoding="utf-8")
    launcher = (ROOT / "run_server.sh").read_text(encoding="utf-8")
    assert setup.startswith("#!/bin/sh\nset -eu")
    assert "python3" in setup and ".venv" in setup and "ffmpeg" in setup
    assert launcher.startswith("#!/bin/sh\nset -eu")
    assert "MEDIADEDUP_DATA_DIR" in launcher
    assert "MEDIADEDUP_MEDIA_ROOTS" in launcher
    assert "MEDIADEDUP_INCREMENTAL_ROOTS" in launcher
    assert "MEDIADEDUP_MEDIA_LOCATION_MODE" not in launcher
    assert "--data-root" in launcher and "--media-root" in launcher
    assert "--incremental-root" in launcher
    assert "First start requires" in launcher


def test_custom_application_icon_is_used_by_web_and_windows_build() -> None:
    assets = ROOT / "src" / "mediadedup" / "web" / "assets"
    index = (ROOT / "src" / "mediadedup" / "web" / "index.html").read_text(encoding="utf-8")
    client = (ROOT / "src" / "mediadedup" / "windows_client.py").read_text(encoding="utf-8")
    build = (ROOT / "scripts" / "build_windows_client.bat").read_text(encoding="utf-8")
    assert (assets / "app-icon.png").is_file() and (assets / "app-icon.ico").is_file()
    with Image.open(assets / "app-icon.ico") as icon:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)}.issubset(icon.ico.sizes())
    assert "app-icon.png" in index
    assert "__ASSET_VERSION__" in index
    assert "SetCurrentProcessExplicitAppUserModelID" in client
    assert '--icon "src\\mediadedup\\web\\assets\\app-icon.ico"' in build


def test_windows_zip_only_packages_the_portable_build(tmp_path, monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from package_windows_client import ASSET_NAME, write_archive

    staging = tmp_path / "stage"
    (staging / "_internal").mkdir(parents=True)
    (staging / "MediaDedupClient.exe").write_bytes(b"MZ")
    (staging / "_internal" / "python311.dll").write_bytes(b"runtime")
    (tmp_path / "client.toml").write_text("unrelated preferences", encoding="utf-8")
    archive = tmp_path / ASSET_NAME
    write_archive(staging, archive, "0.2.42")
    with ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {
            "MediaDedupClient/MediaDedupClient.exe",
            "MediaDedupClient/_internal/client-version.txt",
            "MediaDedupClient/_internal/python311.dll",
        }
        assert bundle.read("MediaDedupClient/_internal/client-version.txt") == b"0.2.42\n"
    for name in ("client.toml", "_internal/CLIENT.toml", "_internal/users.db", ".env", "unexpected.exe"):
        extra = staging / name
        extra.write_text("do not publish", encoding="utf-8")
        with pytest.raises(ValueError, match="Unexpected file"):
            write_archive(staging, archive, "0.2.42")
        extra.unlink()
