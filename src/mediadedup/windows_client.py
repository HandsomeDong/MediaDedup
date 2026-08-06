from __future__ import annotations

import argparse
import json
import ntpath
import os
import subprocess
import tempfile
import tomllib
import urllib.error
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import urlparse


def client_config_path() -> Path:
    override = os.environ.get("MEDIADEDUP_CLIENT_CONFIG")
    if override:
        return Path(override).expanduser().resolve()
    base = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".config"))
    return base / "MediaDedup Client" / "client.toml"


def normalize_server_url(value: str) -> str:
    value = value.strip().rstrip("/")
    if "://" not in value:
        value = "http://" + value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("请输入有效的后端地址，例如 http://192.168.1.20:8765")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("后端地址只能包含协议、IP/主机名和端口")
    return value


@dataclass(slots=True)
class ClientConfig:
    server_url: str = "http://127.0.0.1:8765"
    width: int = 1360
    height: int = 860
    use_embedded_webview: bool = True

    @classmethod
    def load(cls, path: Path | None = None) -> "ClientConfig":
        path = Path(path or client_config_path())
        if not path.exists():
            return cls()
        defaults = cls()
        with path.open("rb") as handle:
            raw = tomllib.load(handle).get("client", {})
        return cls(str(raw.get("server_url", defaults.server_url)), int(raw.get("width", defaults.width)),
                   int(raw.get("height", defaults.height)),
                   bool(raw.get("use_embedded_webview", defaults.use_embedded_webview)))

    def save(self, path: Path | None = None) -> Path:
        path = Path(path or client_config_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        url = normalize_server_url(self.server_url)
        text = ("[client]\n" f'server_url = "{url}"\n' f"width = {self.width}\n"
                f"height = {self.height}\n" f"use_embedded_webview = {'true' if self.use_embedded_webview else 'false'}\n")
        fd, temporary = tempfile.mkstemp(prefix="client-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        return path


def check_server(url: str, timeout: float = 3.0) -> dict[str, object]:
    request = urllib.request.Request(normalize_server_url(url) + "/api/v1/health",
                                     headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise ConnectionError(f"后端返回 HTTP {response.status}")
        return json.loads(response.read().decode("utf-8"))


def resolve_windows_client_path(server_url: str, server_path: str,
                                timeout: float = 5.0) -> str:
    payload = json.dumps({"path": server_path}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        normalize_server_url(server_url) + "/api/v1/storage/windows-client-path",
        data=payload, method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    client_path = str(result.get("path") or "")
    if not result.get("available") or not PureWindowsPath(client_path).is_absolute():
        raise ValueError("该文件所在根目录尚未配置有效的 Windows 访问路径")
    return client_path


def open_in_windows_explorer(client_path: str) -> tuple[str, bool]:
    """Reveal an existing file, or open its nearest existing parent directory.

    Explorer's ``/select`` parser needs the path quoted after the comma when a
    filename contains spaces or parentheses.  A stale media record may point
    at a file that has since moved; in that case opening the existing parent is
    more useful than letting Explorer silently fall back to an unrelated view.
    """
    client_path = str(PureWindowsPath(client_path))
    if '"' in client_path:
        raise ValueError("Windows 路径包含不支持的引号字符")
    if os.path.isfile(client_path):
        subprocess.Popen(f'explorer.exe /select,"{client_path}"', close_fds=True)
        return client_path, True

    directory = client_path if os.path.isdir(client_path) else ntpath.dirname(client_path)
    while directory and not os.path.isdir(directory):
        parent = ntpath.dirname(directory.rstrip("\\/"))
        if not parent or parent == directory:
            break
        directory = parent
    if not directory or not os.path.isdir(directory):
        raise FileNotFoundError(f"映射后的文件及其父目录当前均不可访问：{client_path}")
    subprocess.Popen(["explorer.exe", directory], close_fds=True)
    return directory, False


class WindowsClientBridge:
    """Narrow WebView bridge: resolve server paths through the trusted backend."""

    def __init__(self, server_url: str) -> None:
        self.server_url = normalize_server_url(server_url)

    def reveal_path(self, server_path: str) -> dict[str, object]:
        try:
            client_path = resolve_windows_client_path(self.server_url, server_path)
            opened_path, selected = open_in_windows_explorer(client_path)
            return {"ok": True, "path": client_path, "opened_path": opened_path,
                    "selected": selected}
        except BaseException as exc:
            return {"ok": False, "error": str(exc)}


def _connection_dialog(config: ClientConfig) -> bool:
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title("MediaDedup — 连接后端")
    root.geometry("520x235")
    root.resizable(False, False)
    root.configure(bg="#0d1724")
    accepted = False
    value = tk.StringVar(value=config.server_url)
    status = tk.StringVar(value="请输入 NAS 或小主机上的 MediaDedup 后端地址")
    tk.Label(root, text="连接 MediaDedup 后端", font=("Microsoft YaHei UI", 17, "bold"),
             fg="#59c2ff", bg="#0d1724").pack(anchor="w", padx=28, pady=(24, 8))
    tk.Label(root, textvariable=status, fg="#9caec1", bg="#0d1724").pack(anchor="w", padx=28)
    entry = tk.Entry(root, textvariable=value, font=("Consolas", 11), bg="#17283a", fg="white",
                     insertbackground="white", relief="flat")
    entry.pack(fill="x", padx=28, pady=15, ipady=9)

    def connect() -> None:
        nonlocal accepted
        try:
            url = normalize_server_url(value.get())
            status.set("正在测试连接…")
            root.update_idletasks()
            health = check_server(url)
            config.server_url = url
            config.save()
            accepted = True
            root.destroy()
        except Exception as exc:
            status.set("连接失败，请检查 IP、端口和后端服务")
            messagebox.showerror("无法连接", str(exc), parent=root)

    buttons = tk.Frame(root, bg="#0d1724")
    buttons.pack(fill="x", padx=28)
    tk.Button(buttons, text="测试并连接", command=connect, bg="#197db3", fg="white",
              activebackground="#2495d1", relief="flat", padx=18, pady=8).pack(side="right")
    tk.Button(buttons, text="取消", command=root.destroy, bg="#26384a", fg="white",
              relief="flat", padx=18, pady=8).pack(side="right", padx=10)
    entry.focus_set()
    root.bind("<Return>", lambda _event: connect())
    root.mainloop()
    return accepted


def open_client(config: ClientConfig) -> str:
    url = normalize_server_url(config.server_url)
    if config.use_embedded_webview:
        try:
            import webview  # type: ignore
            # WebView2 keeps a persistent HTTP cache independently from the user's
            # normal browser.  Use a unique document URL and an ephemeral profile so
            # an updated server cannot accidentally execute an older app.js bundle.
            client_url = f"{url}/?client_session={uuid.uuid4().hex}"
            webview.create_window("MediaDedup", client_url, width=config.width, height=config.height,
                                  min_size=(960, 640), background_color="#08101c",
                                  js_api=WindowsClientBridge(url))
            webview.start(gui="edgechromium", private_mode=True)
            return "webview2"
        except (ImportError, RuntimeError):
            pass
    webbrowser.open(url)
    return "browser"


def main() -> int:
    parser = argparse.ArgumentParser(description="MediaDedup Windows 轻量客户端")
    parser.add_argument("--server", help="后端地址，例如 http://192.168.1.20:8765")
    parser.add_argument("--browser", action="store_true", help="强制使用系统浏览器")
    args = parser.parse_args()
    config = ClientConfig.load()
    if args.server:
        config.server_url = normalize_server_url(args.server)
    if args.browser:
        config.use_embedded_webview = False
    try:
        check_server(config.server_url)
    except (OSError, ValueError, urllib.error.URLError, ConnectionError):
        if not _connection_dialog(config):
            return 1
    config.save()
    open_client(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
