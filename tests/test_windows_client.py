from pathlib import Path

import pytest

import mediadedup.windows_client as windows_client
from mediadedup.windows_client import (ClientConfig, WindowsClientBridge,
                                       normalize_server_url, open_client,
                                       open_in_windows_explorer,
                                       resolve_windows_client_path)


def test_client_config_only_persists_backend_and_window_preferences(tmp_path: Path) -> None:
    path = tmp_path / "客户端 配置.toml"
    config = ClientConfig("http://192.168.10.20:8765", 1200, 760, False)
    config.save(path)
    loaded = ClientConfig.load(path)
    assert loaded == config
    text = path.read_text(encoding="utf-8")
    assert "database" not in text and "media" not in text


def test_minimal_downloaded_config_and_packaged_version(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "client.toml"
    path.write_text('[client]\nserver_url = "https://nas.example:8443"\n', encoding="utf-8")
    config = ClientConfig.load(path)
    assert config == ClientConfig("https://nas.example:8443")
    monkeypatch.setattr(windows_client.sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows_client.sys, "_MEIPASS", str(tmp_path), raising=False)
    (tmp_path / "client-version.txt").write_text("0.2.17\n", encoding="ascii")
    assert WindowsClientBridge(config.server_url, config).client_info()["client_version"] == "0.2.17"


def test_self_test_exits_before_loading_preferences_or_connecting(monkeypatch) -> None:
    monkeypatch.setattr(windows_client.sys, "argv", ["client", "--self-test", "0.2.3"])
    monkeypatch.setattr(windows_client, "_self_test", lambda version: 0 if version == "0.2.3" else 2)
    monkeypatch.setattr(ClientConfig, "load", lambda: pytest.fail("unexpected config read"))
    assert windows_client.main() == 0


def test_client_config_path_is_portable_for_source_and_packaged_client(
        tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("MEDIADEDUP_CLIENT_CONFIG", raising=False)
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    monkeypatch.chdir(source_dir)
    assert windows_client.client_config_path() == source_dir / "client.toml"

    executable = tmp_path / "portable" / "MediaDedupClient.exe"
    monkeypatch.setattr(windows_client.sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows_client.sys, "executable", str(executable))
    assert windows_client.client_config_path() == executable.parent / "client.toml"


def test_client_config_environment_override_has_priority(tmp_path: Path, monkeypatch) -> None:
    custom = tmp_path / "自定义" / "connection.toml"
    monkeypatch.setenv("MEDIADEDUP_CLIENT_CONFIG", str(custom))
    assert windows_client.client_config_path() == custom.resolve()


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


def test_windows_client_falls_back_to_original_absolute_path_for_older_server(monkeypatch) -> None:
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_args): return None
        @staticmethod
        def read(): return b'{"available": false, "path": null}'

    monkeypatch.setattr(windows_client.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    original = r"C:\Users\测试 用户\图片 (1).jpg"
    assert resolve_windows_client_path("http://127.0.0.1:8765", original) == original


def test_windows_client_still_requires_mapping_for_linux_server_path(monkeypatch) -> None:
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_args): return None
        @staticmethod
        def read(): return b'{"available": false, "path": null}'

    monkeypatch.setattr(windows_client.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    with pytest.raises(ValueError, match="Windows 访问路径"):
        resolve_windows_client_path("http://127.0.0.1:8765", "/media/图片.jpg")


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
        settings = {"ALLOW_DOWNLOADS": False}

        @staticmethod
        def create_window(_title, url, **kwargs):
            calls["url"] = url
            calls["window"] = kwargs

        @staticmethod
        def start(**kwargs):
            calls["start"] = kwargs

    monkeypatch.setitem(__import__("sys").modules, "webview", FakeWebview)
    assert open_client(ClientConfig("http://nas.local:8765")) == "webview2"
    assert FakeWebview.settings["ALLOW_DOWNLOADS"] is True
    assert calls["window"]["js_api"].client_info()["report_downloads"] is True
    assert str(calls["url"]).startswith("http://nas.local:8765/?client_session=")
    assert calls["start"]["gui"] == "edgechromium"
    assert calls["start"]["private_mode"] is True
    assert Path(str(calls["start"]["storage_path"])).name.startswith("mediadedup-webview-")
    assert Path(str(calls["start"]["icon"])).name == "app-icon.ico"


def test_client_config_remembers_recent_servers_without_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "client.toml"
    config = ClientConfig()
    for index in range(12):
        config.remember_server(f"http://192.168.1.{index + 1}:8765")
    config.remember_server("http://192.168.1.12:8765")
    config.save(path)

    loaded = ClientConfig.load(path)
    assert loaded.server_url == "http://192.168.1.12:8765"
    assert len(loaded.recent_servers) == 10
    assert loaded.recent_servers[0] == loaded.server_url
