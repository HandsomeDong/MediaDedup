from pathlib import Path

import pytest

import mediadedup.windows_client as windows_client
from mediadedup.windows_client import ClientConfig, WindowsClientBridge, normalize_server_url


def test_client_config_only_persists_backend_and_window_preferences(tmp_path: Path) -> None:
    path = tmp_path / "客户端 配置.toml"
    config = ClientConfig("http://192.168.10.20:8765", 1200, 760, False)
    config.save(path)
    loaded = ClientConfig.load(path)
    assert loaded == config
    text = path.read_text(encoding="utf-8")
    assert "database" not in text and "media" not in text


def test_server_url_normalization() -> None:
    assert normalize_server_url("192.168.1.2:8765/") == "http://192.168.1.2:8765"
    assert normalize_server_url("https://nas.local:9443") == "https://nas.local:9443"
    with pytest.raises(ValueError):
        normalize_server_url("http://nas.local:8765/api")


def test_windows_bridge_resolves_mapping_before_opening_explorer(monkeypatch) -> None:
    launched: list[list[str]] = []
    monkeypatch.setattr(windows_client, "resolve_windows_client_path",
                        lambda _url, _path: r"\\192.168.1.20\Media\照片\a.jpg")
    monkeypatch.setattr(windows_client.subprocess, "Popen",
                        lambda command, **_kwargs: launched.append(command))
    result = WindowsClientBridge("http://192.168.1.20:8765").reveal_path("/media/照片/a.jpg")
    assert result["ok"] is True
    assert launched == [["explorer.exe", r"/select,\\192.168.1.20\Media\照片\a.jpg"]]
