from pathlib import Path

import pytest

import mediadedup.windows_client as windows_client
from mediadedup.windows_client import (ClientConfig, WindowsClientBridge,
                                       normalize_server_url, open_client,
                                       open_in_windows_explorer)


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
    launched: list[str | list[str]] = []
    monkeypatch.setattr(windows_client, "resolve_windows_client_path",
                        lambda _url, _path: r"\\192.168.1.20\Media\照片\a file (25).jpg")
    monkeypatch.setattr(windows_client.os.path, "isfile", lambda _path: True)
    monkeypatch.setattr(windows_client.subprocess, "Popen",
                        lambda command, **_kwargs: launched.append(command))
    result = WindowsClientBridge("http://192.168.1.20:8765").reveal_path("/media/照片/a.jpg")
    assert result["ok"] is True
    assert result["selected"] is True
    assert launched == [
        'explorer.exe /select,"\\\\192.168.1.20\\Media\\照片\\a file (25).jpg"'
    ]


def test_windows_explorer_opens_existing_parent_when_media_was_moved(monkeypatch) -> None:
    launched: list[str | list[str]] = []
    file_path = r"\\192.168.1.20\Media\有 空格\missing (25).jpg"
    parent = r"\\192.168.1.20\Media\有 空格"
    monkeypatch.setattr(windows_client.os.path, "isfile", lambda _path: False)
    monkeypatch.setattr(windows_client.os.path, "isdir", lambda path: path == parent)
    monkeypatch.setattr(windows_client.subprocess, "Popen",
                        lambda command, **_kwargs: launched.append(command))

    opened_path, selected = open_in_windows_explorer(file_path)

    assert selected is False
    assert opened_path == parent
    assert launched == [["explorer.exe", parent]]


def test_embedded_client_uses_fresh_private_webview_session(monkeypatch) -> None:
    calls: dict[str, object] = {}

    class FakeWebview:
        @staticmethod
        def create_window(_title, url, **kwargs):
            calls["url"] = url
            calls["window"] = kwargs

        @staticmethod
        def start(**kwargs):
            calls["start"] = kwargs

    monkeypatch.setitem(__import__("sys").modules, "webview", FakeWebview)
    assert open_client(ClientConfig("http://nas.local:8765")) == "webview2"
    assert str(calls["url"]).startswith("http://nas.local:8765/?client_session=")
    assert calls["start"] == {"gui": "edgechromium", "private_mode": True}
