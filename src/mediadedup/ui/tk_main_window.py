from __future__ import annotations

import os
import logging
import queue
import subprocess
import sys
import threading
import tkinter as tk
import sqlite3
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable

from PIL import Image, ImageTk

from mediadedup.config import AppConfig
from mediadedup.db import Database
from mediadedup.features.video import FFmpegUnavailableError, detect_ffmpeg
from mediadedup.services.scanner import ScanService
from mediadedup.services.thumbnails import ThumbnailCache
from mediadedup.services.quarantine import QuarantineService
from mediadedup.services.recycle_bin import RecycleBinService
from mediadedup.services.app_data_reset import AppDataResetService
from mediadedup.ui.comparison import ImageCompareDialog, VideoCompareDialog
from mediadedup.ui.progress_eta import ProgressEta

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:  # File/folder chooser remains available without optional drag/drop package.
    DND_FILES = None
    TkinterDnD = None


def format_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def project_state_text(state: str) -> str:
    return {"idle": "空闲", "scanning": "扫描中", "paused": "已暂停", "cancelling": "取消中",
            "cancelled": "已取消", "completed": "已完成", "error": "失败"}.get(state, state)


def format_local_timestamp(value: str | None, target_timezone: tzinfo | None = None) -> str:
    """Render SQLite CURRENT_TIMESTAMP values (UTC) in the local Windows timezone."""
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        local_timezone = target_timezone or datetime.now().astimezone().tzinfo
        return parsed.astimezone(local_timezone).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def listbox_hit_index(listbox, x: int, y: int) -> int | None:
    """Return only an item whose rendered text box contains the pointer."""
    for index in range(listbox.size()):
        bounds = listbox.bbox(index)
        if not bounds:
            continue
        left, top, width, height = bounds
        if left <= x < left + width and top <= y < top + height:
            return index
    return None


def reveal_in_folder_command(path: Path, platform: str = sys.platform) -> tuple[list[str], bool]:
    """Build a safe reveal command and fall back to the nearest existing parent."""
    path = Path(path)
    if path.exists():
        if platform == "win32":
            return ["explorer", "/select,", os.path.normpath(str(path))], True
        return ["xdg-open", str(path.parent)], True

    directory = path.parent
    while not directory.exists() and directory != directory.parent:
        directory = directory.parent
    if not directory.exists():
        raise FileNotFoundError(f"文件及其所在磁盘当前不可用：{path}")
    if platform == "win32":
        return ["explorer", os.path.normpath(str(directory))], False
    return ["xdg-open", str(directory)], False


def folder_pair_key(left_path: str, right_path: str) -> tuple[str, str]:
    """Case-sensitive, direction-independent key for two direct parent folders."""
    left = os.path.normpath(str(Path(left_path).parent))
    right = os.path.normpath(str(Path(right_path).parent))
    return tuple(sorted((left, right)))


def group_matches_by_folder(rows) -> dict[tuple[str, str], list]:
    """Keep database order so groups and their children remain newest-first."""
    grouped: dict[tuple[str, str], list] = {}
    for row in rows:
        grouped.setdefault(folder_pair_key(row["left_path"], row["right_path"]), []).append(row)
    return grouped


class TaskPage(ttk.Frame):
    def __init__(self, parent: tk.Widget, title: str, action: str) -> None:
        super().__init__(parent, padding=22)
        ttk.Label(self, text=title, style="Heading.TLabel").pack(anchor="w", pady=(0, 12))
        self.paths = tk.Listbox(self, height=7, bg="#151b23", fg="#e8edf2", selectbackground="#285a80",
                                borderwidth=1, relief="solid", selectmode=tk.EXTENDED, exportselection=False)
        self.paths.pack(fill="x")
        bar = ttk.Frame(self); bar.pack(fill="x", pady=10)
        self.add_folder = ttk.Button(bar, text="选择文件夹"); self.add_folder.pack(side="left", padx=(0, 6))
        self.add_files = ttk.Button(bar, text="选择文件"); self.add_files.pack(side="left", padx=6)
        self.remove_paths = ttk.Button(bar, text="删除选中"); self.remove_paths.pack(side="left", padx=6)
        self.clear_paths = ttk.Button(bar, text="清空列表"); self.clear_paths.pack(side="left", padx=6)
        self.start = ttk.Button(bar, text=action, style="Accent.TButton"); self.start.pack(side="right")
        self.cancel = ttk.Button(bar, text="取消"); self.cancel.pack(side="right", padx=5)
        self.resume = ttk.Button(bar, text="恢复"); self.resume.pack(side="right", padx=5)
        self.pause = ttk.Button(bar, text="暂停"); self.pause.pack(side="right", padx=5)
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(self, textvariable=self.status_var).pack(anchor="w", pady=(6, 2))
        self.progress = ttk.Progressbar(self, maximum=1); self.progress.pack(fill="x")
        self.summary_var = tk.StringVar(value="尚无结果")
        ttk.Label(self, textvariable=self.summary_var, justify="left").pack(anchor="w", pady=16)

    def selected_paths(self) -> list[Path]:
        return [Path(value) for value in self.paths.get(0, "end")]


class MultiFolderDialog:
    """Tk has no native multi-directory picker; collect several native selections in one modal."""

    def __init__(self, parent: tk.Misc, title: str, initial_directory: Path) -> None:
        self.parent = parent
        self.initial_directory = Path(initial_directory)
        self.result: list[Path] = []
        self.window = tk.Toplevel(parent)
        self.window.title(title); self.window.geometry("760x420"); self.window.transient(parent)
        self.window.grab_set(); self.window.protocol("WM_DELETE_WINDOW", self._cancel)
        ttk.Label(self.window, text="点击“添加文件夹”可连续加入多个目录，确认前可多选移除。",
                  padding=10).pack(anchor="w")
        self.folders = tk.Listbox(self.window, selectmode=tk.EXTENDED, exportselection=False,
                                  bg="#151b23", fg="#e8edf2", selectbackground="#285a80")
        self.folders.pack(fill="both", expand=True, padx=10, pady=5)
        bar = ttk.Frame(self.window, padding=10); bar.pack(fill="x")
        ttk.Button(bar, text="添加文件夹…", command=self._add).pack(side="left", padx=3)
        ttk.Button(bar, text="移除选中", command=self._remove).pack(side="left", padx=3)
        ttk.Button(bar, text="取消", command=self._cancel).pack(side="right", padx=3)
        ttk.Button(bar, text="确定", command=self._confirm, style="Accent.TButton").pack(side="right", padx=3)

    def show(self) -> list[Path]:
        self.window.wait_window()
        return self.result

    def _add(self) -> None:
        selected = filedialog.askdirectory(parent=self.window, title="添加文件夹",
                                           initialdir=str(self.initial_directory))
        if selected and selected not in self.folders.get(0, "end"):
            self.folders.insert("end", selected)
            self.initial_directory = Path(selected).parent

    def _remove(self) -> None:
        for index in reversed(self.folders.curselection()):
            self.folders.delete(index)

    def _confirm(self) -> None:
        self.result = [Path(value) for value in self.folders.get(0, "end")]
        self.window.destroy()

    def _cancel(self) -> None:
        self.result = []
        self.window.destroy()


class ProjectPage(ttk.Frame):
    def __init__(self, parent: tk.Widget) -> None:
        super().__init__(parent, padding=18)
        ttk.Label(self, text="扫描项目", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(self, text="每个项目保存名称、绝对路径、扫描统计和目录内媒体信息。删除项目不会删除媒体文件。").pack(anchor="w", pady=(0, 10))
        columns = ("name", "path", "online", "scan_state", "progress", "current", "count", "size", "last_scan")
        self.projects = ttk.Treeview(self, columns=columns, show="headings", height=14)
        titles = ("项目名称", "绝对路径", "路径状态", "扫描状态", "进度", "当前文件/阶段", "文件数", "总大小", "最近扫描")
        widths = (130, 330, 80, 100, 100, 230, 80, 90, 145)
        for key, title, width in zip(columns, titles, widths):
            self.projects.heading(key, text=title); self.projects.column(key, width=width, stretch=key in {"path", "current"})
        colors = {"idle": "#263241", "scanning": "#155e75", "paused": "#78580d", "cancelling": "#9a3412",
                  "cancelled": "#4b5563", "completed": "#166534", "error": "#991b1b", "offline": "#6b2148"}
        for state, color in colors.items(): self.projects.tag_configure(state, background=color, foreground="#ffffff")
        self.projects.pack(fill="both", expand=True, pady=8)
        bar = ttk.Frame(self); bar.pack(fill="x", pady=5)
        self.create = ttk.Button(bar, text="新建项目"); self.create.pack(side="left", padx=3)
        self.rename = ttk.Button(bar, text="重命名项目"); self.rename.pack(side="left", padx=3)
        self.relocate = ttk.Button(bar, text="重新选择路径"); self.relocate.pack(side="left", padx=3)
        self.delete = ttk.Button(bar, text="删除项目记录"); self.delete.pack(side="left", padx=3)
        self.start = ttk.Button(bar, text="全量扫描所选项目", style="Accent.TButton"); self.start.pack(side="right", padx=3)
        self.cancel = ttk.Button(bar, text="取消"); self.cancel.pack(side="right", padx=3)
        self.resume = ttk.Button(bar, text="恢复"); self.resume.pack(side="right", padx=3)
        self.pause = ttk.Button(bar, text="暂停"); self.pause.pack(side="right", padx=3)
        file_bar = ttk.Frame(self); file_bar.pack(fill="x", pady=5)
        self.add_files = ttk.Button(file_bar, text="给项目新增文件（可多选）"); self.add_files.pack(side="left", padx=3)
        self.add_folder = ttk.Button(file_bar, text="给项目新增文件夹（可多选）"); self.add_folder.pack(side="left", padx=3)
        self.remove_files = ttk.Button(file_bar, text="从项目删除文件（回收站）"); self.remove_files.pack(side="left", padx=3)
        self.remove_folders = ttk.Button(file_bar, text="从项目删除文件夹（回收站）"); self.remove_folders.pack(side="left", padx=3)
        exclude_bar = ttk.Frame(self); exclude_bar.pack(fill="x", pady=5)
        self.exclude_files = ttk.Button(exclude_bar, text="排除扫描文件（可多选）"); self.exclude_files.pack(side="left", padx=3)
        self.exclude_folders = ttk.Button(exclude_bar, text="排除扫描文件夹（可多选）"); self.exclude_folders.pack(side="left", padx=3)
        self.manage_exclusions = ttk.Button(exclude_bar, text="管理排除项"); self.manage_exclusions.pack(side="left", padx=3)
        ttk.Label(exclude_bar, text="排除只影响扫描，不会移动或删除磁盘文件。",
                  foreground="#7dd3fc").pack(side="left", padx=8)
        self.status_var = tk.StringVar(value="当前没有正在扫描的项目")
        self.status_label = ttk.Label(self, textvariable=self.status_var, style="ProjectStatus.TLabel")
        self.status_label.pack(anchor="w", pady=(8, 2))
        self.progress = ttk.Progressbar(self, maximum=1); self.progress.pack(fill="x")

    def selected_id(self) -> int | None:
        selected = self.projects.selection()
        return int(selected[0]) if selected else None


class MainWindow:
    """Tk/ttk desktop shell; all I/O work is dispatched to background threads."""

    def __init__(self, database: Database, config: AppConfig) -> None:
        root_type = TkinterDnD.Tk if TkinterDnD else tk.Tk
        self.root = root_type()
        self.database = database
        self.config = config
        self.scanner = ScanService(database, config)
        self.cache = ThumbnailCache(config.thumbnail.cache_dir, config.thumbnail.max_size_mb)
        self.quarantine_service = QuarantineService(database, config.quarantine.directory)
        self.recycle_bin_service = RecycleBinService(database)
        self.app_data_reset_service = AppDataResetService(config)
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.task_etas: dict[TaskPage | ProjectPage, ProgressEta] = {}
        self.active_page: TaskPage | ProjectPage | None = None
        self.preview_photos: list[ImageTk.PhotoImage] = []
        self.preview_request_id = 0
        self.batch_recycle_running = False
        self.active_project_id: int | None = None
        self.active_project_name: str | None = None
        self.root.title("MediaDedup — 本地媒体智能查重")
        self.root.geometry("1180x760")
        self.root.minsize(900, 620)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._style()
        self._build()
        self._enable_drop()
        self.root.after(80, self._drain_events)
        self.root.after(350, self.validate_project_paths)
        self.refresh_all()

    def mainloop(self) -> None:
        self.root.mainloop()

    def _style(self) -> None:
        self.root.configure(bg="#11151b")
        style = ttk.Style(self.root)
        self.style = style
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background="#11151b", foreground="#e8edf2", fieldbackground="#151b23", font=("Segoe UI", 10))
        style.configure("TFrame", background="#11151b")
        style.configure("TLabel", background="#11151b", foreground="#e8edf2")
        style.configure("Heading.TLabel", font=("Segoe UI", 19, "bold"), foreground="#72c7ff")
        style.configure("ProjectStatus.TLabel", font=("Segoe UI", 11, "bold"), foreground="#9ca3af")
        style.configure("Hero.TLabel", font=("Segoe UI", 28, "bold"), foreground="#72c7ff")
        style.configure("Card.TLabel", background="#1b2430", padding=18)
        style.configure("Path.TLabel", background="#11151b", foreground="#d7e3ed", font=("Segoe UI", 8))
        style.configure("TButton", background="#273445", foreground="#e8edf2", padding=(10, 7))
        style.map("TButton", background=[("active", "#33455a")])
        style.configure("Accent.TButton", background="#1675ae")
        style.configure("Danger.TButton", background="#991b1b", foreground="#ffffff")
        style.map("Danger.TButton", background=[("active", "#b91c1c")])
        style.configure("Treeview", background="#151b23", foreground="#e8edf2", fieldbackground="#151b23", rowheight=27)
        style.configure("Treeview.Heading", background="#202a36", foreground="#e8edf2")
        style.map("Treeview", background=[("selected", "#285a80")])

    def _build(self) -> None:
        outer = ttk.Frame(self.root); outer.pack(fill="both", expand=True)
        nav = tk.Listbox(outer, width=19, bg="#171d26", fg="#e8edf2", selectbackground="#285a80",
                         activestyle="none", borderwidth=0, font=("Segoe UI", 11), exportselection=False)
        nav.pack(side="left", fill="y")
        names = ["首页仪表盘", "扫描项目", "增量查重", "重复组", "隔离区", "错误记录", "设置"]
        for name in names: nav.insert("end", f"  {name}")
        self.container = ttk.Frame(outer); self.container.pack(side="left", fill="both", expand=True)
        self.pages: list[ttk.Frame] = []
        self.pages.append(self._dashboard())
        self.project_page = ProjectPage(self.container); self.pages.append(self.project_page)
        self.incremental_page = TaskPage(self.container, "增量查重（可拖入文件或文件夹）", "开始增量查重"); self.pages.append(self.incremental_page)
        self._build_incremental_project_controls()
        self.pages.append(self._results())
        self.pages.append(self._quarantine_page())
        self.pages.append(self._errors())
        self.pages.append(self._settings())
        for page in self.pages: page.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.nav = nav
        nav.bind("<<ListboxSelect>>", self._nav_selected)
        nav.bind("<Button-1>", self._nav_click)
        nav.selection_set(0); self._show(0)
        for page in (self.incremental_page,):
            page.add_folder.configure(command=lambda p=page: self._add_folder(p))
            page.add_files.configure(command=lambda p=page: self._add_files(p))
            page.remove_paths.configure(command=lambda p=page: self._remove_selected_paths(p))
            page.clear_paths.configure(command=lambda p=page: p.paths.delete(0, "end"))
            page.pause.configure(command=lambda p=page: self.pause_task(p))
            page.resume.configure(command=lambda p=page: self.resume_or_recover(p))
            page.cancel.configure(command=self.scanner.controller.cancel)
        self.incremental_page.start.configure(command=lambda: self.start_scan(self.incremental_page, True))
        self.project_page.create.configure(command=self.create_project)
        self.project_page.rename.configure(command=self.rename_project)
        self.project_page.relocate.configure(command=self.relocate_project)
        self.project_page.delete.configure(command=self.delete_project)
        self.project_page.add_files.configure(command=lambda: self.add_paths_to_selected_project(False))
        self.project_page.add_folder.configure(command=lambda: self.add_paths_to_selected_project(True))
        self.project_page.remove_files.configure(command=lambda: self.remove_paths_from_selected_project(False))
        self.project_page.remove_folders.configure(command=lambda: self.remove_paths_from_selected_project(True))
        self.project_page.exclude_files.configure(command=lambda: self.add_project_exclusions(False))
        self.project_page.exclude_folders.configure(command=lambda: self.add_project_exclusions(True))
        self.project_page.manage_exclusions.configure(command=self.manage_project_exclusions)
        self.project_page.start.configure(command=self.scan_selected_project)
        self.project_page.pause.configure(command=self.pause_project_scan)
        self.project_page.resume.configure(command=self.resume_project_scan)
        self.project_page.cancel.configure(command=self.cancel_project_scan)

    def _build_incremental_project_controls(self) -> None:
        page = self.incremental_page
        target = ttk.LabelFrame(page, text="查重范围", padding=8); target.pack(fill="x", pady=(4, 6))
        ttk.Label(target, text="目标项目：").pack(side="left")
        self.incremental_target = ttk.Combobox(target, state="readonly", width=34)
        self.incremental_target.pack(side="left", padx=6)
        ttk.Label(target, text="选择项目后，只与该项目中的现有文件比较。", foreground="#7dd3fc").pack(side="left", padx=8)
        batches = ttk.LabelFrame(page, text="项目增量批次结果", padding=6); batches.pack(fill="both", expand=True, pady=4)
        top = ttk.Frame(batches); top.pack(fill="x")
        self.incremental_batch = ttk.Combobox(top, state="readonly", width=58)
        self.incremental_batch.pack(side="left", padx=(0, 6)); self.incremental_batch.bind("<<ComboboxSelected>>", lambda _e: self.refresh_incremental_matches())
        ttk.Button(top, text="刷新批次", command=self.refresh_incremental_batches).pack(side="left")
        ttk.Button(top, text="打开外部文件夹", command=lambda: self.open_incremental_folder(False)).pack(side="left", padx=3)
        ttk.Button(top, text="打开项目文件夹", command=lambda: self.open_incremental_folder(True)).pack(side="left", padx=3)
        ttk.Button(top, text="外部文件移入回收站", command=self.recycle_incremental_source).pack(side="left", padx=3)
        columns = ("source", "project", "score", "type", "evidence")
        self.incremental_matches = ttk.Treeview(batches, columns=columns, show="headings", height=6)
        for key, title, width in zip(columns, ("外部新增文件", "项目内文件", "相似度", "类型", "依据"), (260, 260, 75, 145, 310)):
            self.incremental_matches.heading(key, text=title); self.incremental_matches.column(key, width=width, stretch=key in {"source", "project", "evidence"})
        scroll = ttk.Scrollbar(batches, orient="vertical", command=self.incremental_matches.yview)
        self.incremental_matches.configure(yscrollcommand=scroll.set)
        self.incremental_matches.pack(side="left", fill="both", expand=True, pady=5); scroll.pack(side="right", fill="y", pady=5)
        self.incremental_project_ids: dict[str, int | None] = {"全媒体库": None}
        self.incremental_batch_ids: dict[str, int] = {}
        self.incremental_match_rows: dict[str, sqlite3.Row] = {}

    def _dashboard(self) -> ttk.Frame:
        page = ttk.Frame(self.container, padding=28)
        ttk.Label(page, text="MediaDedup", style="Hero.TLabel").pack(anchor="w")
        ttk.Label(page, text="图片与视频完全在本机分析，不上传、不遥测、不自动删除。").pack(anchor="w", pady=(3, 24))
        self.dashboard_var = tk.StringVar()
        ttk.Label(page, textvariable=self.dashboard_var, style="Card.TLabel", justify="left").pack(fill="x", pady=8)
        try:
            ffmpeg, _ = detect_ffmpeg(); status = f"FFmpeg 状态：可用\n{ffmpeg}"
        except FFmpegUnavailableError as exc:
            status = f"FFmpeg 状态：不可用 — {exc}"
        ttk.Label(page, text=status, style="Card.TLabel", justify="left").pack(fill="x", pady=8)
        return page

    def _results(self) -> ttk.Frame:
        page = ttk.Frame(self.container, padding=18)
        heading = ttk.Frame(page); heading.pack(fill="x")
        ttk.Label(heading, text="重复组", style="Heading.TLabel").pack(side="left")
        self.results_threshold_var = tk.StringVar()
        ttk.Label(heading, textvariable=self.results_threshold_var, foreground="#fbbf24").pack(side="right", padx=8)
        self.results_view_mode = tk.StringVar(value="raw")
        ttk.Radiobutton(heading, text="按文件夹聚合", value="grouped", variable=self.results_view_mode,
                        command=self.refresh_results).pack(side="right", padx=3)
        ttk.Radiobutton(heading, text="原始展示", value="raw", variable=self.results_view_mode,
                        command=self.refresh_results).pack(side="right", padx=3)
        columns = ("time", "level", "score", "type", "left", "right", "evidence")
        table_frame = ttk.Frame(page)
        table_frame.pack(fill="both", expand=True, pady=8)
        self.results = ttk.Treeview(table_frame, columns=columns, show="headings", height=13)
        self.results.heading("#0", text="文件夹组合")
        self.results.column("#0", width=0, minwidth=0, stretch=False)
        titles = ("扫描时间", "等级", "相似度", "类型", "文件 A", "文件 B", "判定依据")
        widths = (145, 100, 80, 160, 250, 250, 320)
        for key, title, width in zip(columns, titles, widths):
            self.results.heading(key, text=title); self.results.column(key, width=width, stretch=key in {"left", "right", "evidence"})
        vertical_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.results.yview)
        horizontal_scroll = ttk.Scrollbar(table_frame, orient="horizontal", command=self.results.xview)
        self.results.configure(yscrollcommand=vertical_scroll.set, xscrollcommand=horizontal_scroll.set)
        self.results.grid(row=0, column=0, sticky="nsew")
        vertical_scroll.grid(row=0, column=1, sticky="ns")
        horizontal_scroll.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1); table_frame.columnconfigure(0, weight=1)
        self.results.bind("<<TreeviewSelect>>", lambda _event: self._result_selected())
        self.results.bind("<Double-1>", self._toggle_result_group)
        preview_frame = ttk.Frame(page, style="Card.TFrame", padding=8)
        preview_frame.pack(fill="x", pady=6)
        # Keep a stable preview height so asynchronously generated thumbnails do not
        # move the result list, while reserving enough room for two wrapped paths.
        preview_frame.configure(height=320)
        preview_frame.grid_propagate(False)
        preview_frame.columnconfigure(0, weight=1); preview_frame.columnconfigure(1, weight=1)
        preview_frame.rowconfigure(0, weight=1)
        self.preview_a = ttk.Label(preview_frame, text="文件 A：选择结果后按需生成预览", style="Card.TLabel", anchor="center")
        self.preview_b = ttk.Label(preview_frame, text="文件 B：选择结果后按需生成预览", style="Card.TLabel", anchor="center")
        self.preview_a.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self.preview_b.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self.preview_caption_a = ttk.Label(preview_frame, text="文件 A", anchor="w", justify="left",
                                           wraplength=640, style="Path.TLabel")
        self.preview_caption_b = ttk.Label(preview_frame, text="文件 B", anchor="w", justify="left",
                                           wraplength=640, style="Path.TLabel")
        self.preview_caption_a.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(4, 0))
        self.preview_caption_b.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(4, 0))
        self.match_detail_var = tk.StringVar(value="")
        ttk.Label(page, textvariable=self.match_detail_var, wraplength=1040, justify="left").pack(fill="x", pady=4)
        bar = ttk.Frame(page); bar.pack(fill="x")
        actions = (("复制路径", self.copy_path), ("打开文件", self.open_file), ("打开两个所在文件夹", self.open_folders),
                   ("图片/视频对比", self.show_comparison), ("显示清晰预览", lambda: self.load_preview(False)),
                   ("移入隔离区", self.quarantine_selected), ("隐藏预览", self.hide_preview), ("标记不是重复并忽略", self.ignore_pair))
        for label, command in actions: ttk.Button(bar, text=label, command=command).pack(side="left", padx=3)
        file_bar = ttk.Frame(page); file_bar.pack(fill="x", pady=(5, 0))
        ttk.Button(file_bar, text="打开文件A所在文件夹", command=lambda: self.open_side_folder("A")).pack(side="left", padx=3)
        ttk.Button(file_bar, text="打开文件B所在文件夹", command=lambda: self.open_side_folder("B")).pack(side="left", padx=3)
        self.recycle_a_button = ttk.Button(file_bar, text="删除选中文件A（回收站）", command=lambda: self.recycle_side("A"))
        self.recycle_a_button.pack(side="left", padx=3)
        self.recycle_b_button = ttk.Button(file_bar, text="删除选中文件B（回收站）", command=lambda: self.recycle_side("B"))
        self.recycle_b_button.pack(side="left", padx=3)
        ttk.Label(file_bar, text="删除操作会先确认并移入系统回收站，不会永久删除。", foreground="#fbbf24").pack(side="left", padx=12)
        cleanup_bar = ttk.Frame(page); cleanup_bar.pack(fill="x", pady=(5, 0))
        ttk.Button(cleanup_bar, text="清理选中重复记录", command=self.delete_selected_match).pack(side="left", padx=3)
        ttk.Button(cleanup_bar, text="一键清空全部重复记录", command=self.clear_all_matches).pack(side="left", padx=3)
        ttk.Label(cleanup_bar, text="仅清理数据库中的判定结果，不删除媒体文件。").pack(side="left", padx=12)
        return page

    def _quarantine_page(self) -> ttk.Frame:
        page = ttk.Frame(self.container, padding=18)
        ttk.Label(page, text="安全隔离区", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(page, text="文件移动前必须确认；原路径、隔离路径和操作时间均会保存。这里不提供永久删除。").pack(anchor="w")
        columns = ("original", "quarantine", "status", "time", "note")
        self.quarantine_tree = ttk.Treeview(page, columns=columns, show="headings")
        for key, title, width in zip(columns, ("原路径", "隔离路径", "状态", "操作时间", "说明"), (350, 350, 90, 150, 200)):
            self.quarantine_tree.heading(key, text=title); self.quarantine_tree.column(key, width=width, stretch=key in {"original", "quarantine", "note"})
        self.quarantine_tree.pack(fill="both", expand=True, pady=8)
        bar = ttk.Frame(page); bar.pack(fill="x")
        ttk.Button(bar, text="恢复所选文件", command=self.restore_quarantine).pack(side="left", padx=3)
        ttk.Button(bar, text="刷新", command=self.refresh_quarantine).pack(side="left", padx=3)
        ttk.Button(bar, text="查看操作审计", command=self.show_audit).pack(side="left", padx=3)
        return page

    def _errors(self) -> ttk.Frame:
        page = ttk.Frame(self.container, padding=18)
        ttk.Label(page, text="错误记录", style="Heading.TLabel").pack(anchor="w")
        columns = ("job", "stage", "path", "kind", "message")
        self.errors = ttk.Treeview(page, columns=columns, show="headings")
        for key, title, width in zip(columns, ("任务", "阶段", "文件", "类型", "信息"), (60, 90, 360, 110, 360)):
            self.errors.heading(key, text=title); self.errors.column(key, width=width, stretch=key in {"path", "message"})
        self.errors.pack(fill="both", expand=True)
        bar = ttk.Frame(page); bar.pack(fill="x", pady=8)
        ttk.Button(bar, text="刷新", command=self.refresh_errors).pack(side="left")
        ttk.Button(bar, text="打开文件所在文件夹", command=self.open_error_folder).pack(side="left", padx=6)
        ttk.Button(bar, text="重试所选任务的失败文件", command=self.retry_selected_error).pack(side="left", padx=6)
        ttk.Button(bar, text="标记选中为已解决", command=self.resolve_selected_error).pack(side="left", padx=6)
        ttk.Button(bar, text="删除选中错误", command=self.delete_selected_error).pack(side="left", padx=6)
        ttk.Button(bar, text="清理已解决记录", command=self.clear_all_errors).pack(side="left", padx=6)
        self.errors.bind("<Double-1>", lambda _event: self.open_error_folder())
        return page

    def _settings(self) -> ttk.Frame:
        page = ttk.Frame(self.container, padding=22)
        ttk.Label(page, text="设置", style="Heading.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 16))
        self.image_workers = tk.IntVar(value=self.config.scan.image_workers)
        self.video_workers = tk.IntVar(value=self.config.scan.video_workers)
        self.cache_mb = tk.IntVar(value=self.config.thumbnail.max_size_mb)
        self.similarity_percent = tk.DoubleVar(value=self.config.matching.display_similarity_threshold * 100)
        self.same_directory_var = tk.BooleanVar(value=self.config.matching.compare_same_directory_files)
        self.blur_var = tk.BooleanVar(value=self.config.privacy.blur_previews)
        self.clear_exit_var = tk.BooleanVar(value=self.config.privacy.clear_thumbnails_on_exit)
        self.similarity_spinbox = ttk.Spinbox(page, from_=50, to=100, increment=1,
                                              textvariable=self.similarity_percent, width=8,
                                              command=self._commit_similarity_threshold)
        self.similarity_spinbox.bind("<Return>", lambda _event: self._commit_similarity_threshold())
        self.similarity_spinbox.bind("<FocusOut>", lambda _event: self._commit_similarity_threshold(False))
        rows = (("图片并发", ttk.Spinbox(page, from_=1, to=16, textvariable=self.image_workers, width=8)),
                ("视频并发（最多 2）", ttk.Spinbox(page, from_=1, to=2, textvariable=self.video_workers, width=8)),
                ("视频采样", ttk.Label(page, text="极度精简：8 / 12 / 16 / 24 帧，不执行场景扫描", foreground="#7dd3fc")),
                ("图片匹配", ttk.Label(page, text="平衡：最多 60 个轻量候选 / 20 次 ORB，分桶半径 1", foreground="#7dd3fc")),
                ("重复结果相似度阈值（%）", self.similarity_spinbox),
                ("检测同一文件夹内文件", ttk.Checkbutton(page, variable=self.same_directory_var)),
                ("缩略图缓存上限（MB）", ttk.Spinbox(page, from_=64, to=4096, textvariable=self.cache_mb, width=8)),
                ("默认模糊预览", ttk.Checkbutton(page, variable=self.blur_var)),
                ("退出自动清理缓存", ttk.Checkbutton(page, variable=self.clear_exit_var)))
        for index, (label, widget) in enumerate(rows, 1):
            ttk.Label(page, text=label).grid(row=index, column=0, sticky="w", padx=(0, 20), pady=6); widget.grid(row=index, column=1, sticky="w")
        action_row = len(rows) + 1
        ttk.Button(page, text="应用设置", command=self.apply_settings).grid(row=action_row, column=0, sticky="w", pady=18)
        ttk.Button(page, text="一键清理缩略图缓存", command=self.clear_cache).grid(row=action_row, column=1, sticky="w", pady=18)
        ttk.Separator(page, orient="horizontal").grid(row=action_row + 1, column=0, columnspan=2, sticky="ew", pady=(12, 10))
        ttk.Button(page, text="清除所有应用数据", command=self.clear_all_app_data,
                   style="Danger.TButton").grid(row=action_row + 2, column=0, sticky="w", pady=8)
        ttk.Label(page, text="永久清除数据库、项目、特征、重复结果、缩略图、日志和配置；不会删除原始媒体。",
                  foreground="#fca5a5").grid(row=action_row + 2, column=1, sticky="w", padx=12)
        return page

    def _nav_selected(self, _event=None) -> None:
        selection = self.nav.curselection()
        if selection:
            self._show(int(selection[0]))

    def _nav_click(self, event) -> str:
        # Tk's Listbox class binding selects the nearest row even when the user
        # clicks empty space. Handle valid item clicks ourselves and always stop
        # that default binding, so blank space can never select the last item.
        index = listbox_hit_index(self.nav, event.x, event.y)
        if index is not None:
            self.nav.selection_clear(0, "end")
            self.nav.selection_set(index)
            self.nav.activate(index)
            self._show(index)
        return "break"

    def _show(self, index: int) -> None:
        self.pages[index].tkraise()
        if index == 1: self.refresh_projects()
        if index == 3: self.refresh_results()
        if index == 4: self.refresh_quarantine()
        if index == 5: self.refresh_errors()

    def _add_folder(self, page: TaskPage) -> None:
        if value := filedialog.askdirectory(title="选择目录"): page.paths.insert("end", value)

    def _add_files(self, page: TaskPage) -> None:
        for value in filedialog.askopenfilenames(title="选择媒体文件"): page.paths.insert("end", value)

    def _remove_selected_paths(self, page: TaskPage) -> None:
        for index in reversed(page.paths.curselection()):
            page.paths.delete(index)

    def _enable_drop(self) -> None:
        if not DND_FILES:
            return
        self.root.drop_target_register(DND_FILES)
        self.root.dnd_bind("<<Drop>>", self._on_drop)

    def _on_drop(self, event) -> str:
        for value in self.root.tk.splitlist(event.data): self.incremental_page.paths.insert("end", value)
        self.nav.selection_clear(0, "end"); self.nav.selection_set(2); self._show(2)
        return event.action

    def _background(self, page: TaskPage | ProjectPage, operation: Callable) -> None:
        page.start.configure(state="disabled")
        page.status_var.set("正在统计文件，预计时间将在取得处理样本后显示…")
        self.active_page = page
        estimate = ProgressEta()
        self.task_etas[page] = estimate
        def progress(done: int, total: int, text: str) -> None:
            eta = estimate.update(done, total, text)
            self.events.put(("progress", (page, done, total, text, eta)))
        def run() -> None:
            try: self.events.put(("result", (page, operation(progress))))
            except Exception as exc: self.events.put(("error", (page, f"{type(exc).__name__}: {exc}")))
        threading.Thread(target=run, name="ui-task", daemon=True).start()

    def start_scan(self, page: TaskPage, incremental: bool) -> None:
        if not self._commit_similarity_threshold(False):
            messagebox.showerror("相似度阈值无效", "请输入 50 到 100 之间的数字。")
            return
        paths = page.selected_paths()
        if not paths: messagebox.showinfo("提示", "请先选择目录或文件"); return
        self.scanner.controller.resume()
        if incremental:
            project_id = self.incremental_project_ids.get(self.incremental_target.get())
            if project_id is not None:
                self._background(page, lambda progress: self.scanner.project_incremental_scan(project_id, paths, progress))
                return
        method = self.scanner.incremental_scan if incremental else self.scanner.scan
        self._background(page, lambda progress: method(paths, progress=progress))

    def resume_or_recover(self, page: TaskPage | ProjectPage) -> None:
        if self.active_page is page:
            self.scanner.controller.resume()
            if estimate := self.task_etas.get(page):
                estimate.resume()
            return
        jobs = self.database.resumable_jobs()
        if not jobs:
            page.status_var.set("没有可恢复的历史任务")
            return
        job_id = int(jobs[-1]["id"])
        self._background(page, lambda progress: self.scanner.resume_job(job_id, progress))

    def _drain_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "previews":
                    request_id, left_result, right_result, left_caption, right_caption = payload
                    if request_id != self.preview_request_id:
                        continue
                    vertical_view = self.results.yview()
                    horizontal_view = self.results.xview()
                    photos: list[ImageTk.PhotoImage] = []
                    for label, (thumbnail, error) in zip((self.preview_a, self.preview_b), (left_result, right_result)):
                        if thumbnail is None:
                            label.configure(image="", text=f"无法生成预览\n{error}")
                            continue
                        with Image.open(thumbnail) as image:
                            photo = ImageTk.PhotoImage(image.copy())
                        photos.append(photo)
                        label.configure(image=photo, text="")
                    self.preview_photos = photos
                    self.preview_caption_a.configure(text=left_caption)
                    self.preview_caption_b.configure(text=right_caption)
                    if vertical_view:
                        self.root.after_idle(lambda value=vertical_view[0]: self.results.yview_moveto(value))
                    if horizontal_view:
                        self.root.after_idle(lambda value=horizontal_view[0]: self.results.xview_moveto(value))
                elif kind == "progress":
                    page, done, total, text, eta = payload
                    page.progress.configure(maximum=max(1, total), value=done)
                    page.status_var.set(f"{text}　{done:,}/{total:,}　预计剩余：{eta}")
                    if page is self.project_page:
                        page.status_var.set(f"正在扫描项目：{self.active_project_name or '-'}　{text}　{done:,}/{total:,}　预计剩余：{eta}")
                        self.style.configure("ProjectStatus.TLabel", foreground="#38bdf8")
                        self._update_active_project_row(done, total, f"{text}；预计剩余 {eta}", "scanning")
                elif kind == "batch_recycle":
                    side, result = payload
                    self.batch_recycle_running = False
                    self.recycle_a_button.configure(state="normal")
                    self.recycle_b_button.configure(state="normal")
                    self.hide_preview(); self.refresh_all()
                    message = f"文件 {side} 批量处理完成：成功 {len(result.successful)} 个"
                    if result.failures:
                        preview = "\n".join(f"{path}：{error}" for path, error in result.failures[:6])
                        messagebox.showwarning("批量回收站操作部分失败",
                            f"{message}，失败 {len(result.failures)} 个。\n\n{preview}")
                    else:
                        messagebox.showinfo("批量回收站操作完成", message)
                elif kind == "error":
                    page, message = payload; page.start.configure(state="normal"); page.status_var.set("失败"); self.active_page = None
                    self.task_etas.pop(page, None); messagebox.showerror("任务失败", message)
                    if page is self.project_page:
                        page.status_var.set(f"项目操作失败：{self.active_project_name or '-'}　{message}")
                        self.style.configure("ProjectStatus.TLabel", foreground="#f87171")
                        self.active_project_id = None; self.active_project_name = None
                    self.refresh_all()
                else:
                    page, result = payload; page.start.configure(state="normal"); page.status_var.set("完成"); self.active_page = None
                    self.task_etas.pop(page, None)
                    if isinstance(page, TaskPage): page.summary_var.set("特征与重复关系已保存，请查看本页批次结果或“重复组”。")
                    elif page is self.project_page:
                        page.status_var.set(f"项目操作已结束：{self.active_project_name or '-'}")
                        self.style.configure("ProjectStatus.TLabel", foreground="#4ade80")
                        self.active_project_id = None; self.active_project_name = None
                    self.refresh_all()
                    if page is self.incremental_page:
                        self.refresh_incremental_batches()
        except queue.Empty:
            pass
        self.root.after(80, self._drain_events)

    def refresh_all(self) -> None:
        with self.database.connect() as con:
            media = con.execute("SELECT COUNT(*),COALESCE(SUM(file_size),0) FROM media_item").fetchone()
            matches = con.execute("""SELECT COUNT(*) FROM duplicate_match
                WHERE similarity_level='exact' OR similarity>=?""",
                (self.config.matching.display_similarity_threshold,)).fetchone()[0]
            pending = con.execute("SELECT COUNT(*) FROM media_item WHERE scan_status='pending'").fetchone()[0]
            failed = con.execute("SELECT COUNT(*) FROM media_item WHERE scan_status='error'").fetchone()[0]
        self.dashboard_var.set(f"媒体库：{media[0]:,} 个文件 · {format_size(media[1])}\n疑似重复：{matches:,} 对\n"
                               f"待处理：{pending:,}\n失败：{failed:,}")
        self.refresh_projects(); self.refresh_results(); self.refresh_quarantine(); self.refresh_errors(); self.refresh_incremental_batches()

    def refresh_projects(self) -> None:
        self.project_page.projects.delete(*self.project_page.projects.get_children())
        for row in self.database.list_projects():
            state = row["scan_state"] or "idle"
            tag = state if row["is_online"] else "offline"
            progress = f"{row['scan_progress_done']:,}/{row['scan_progress_total']:,}" if row["scan_progress_total"] else "-"
            self.project_page.projects.insert("", "end", iid=str(row["id"]), tags=(tag,), values=(row["name"], row["path"],
                "在线" if row["is_online"] else "路径缺失", project_state_text(state), progress,
                row["current_scan_path"] or row["last_scan_error"] or "-", f"{row['total_count']:,}",
                format_size(row["total_bytes"]), format_local_timestamp(row["last_scanned_at"]) if row["last_scanned_at"] else "从未"))
        current = self.incremental_target.get() if hasattr(self, "incremental_target") else "全媒体库"
        self.incremental_project_ids = {"全媒体库": None}
        for row in self.database.list_projects():
            if row["is_online"]:
                self.incremental_project_ids[f"{row['name']} · {row['path']}"] = int(row["id"])
        values = list(self.incremental_project_ids)
        self.incremental_target.configure(values=values)
        self.incremental_target.set(current if current in self.incremental_project_ids else "全媒体库")

    def refresh_incremental_batches(self) -> None:
        if not hasattr(self, "incremental_batch"):
            return
        rows = [row for row in self.database.list_incremental_batches()
                if str(row["mode"]) == "compare"]
        self.incremental_batch_ids = {
            f"#{row['id']} · {row['project_name']} · {'相对查重' if row['mode']=='compare' else '追加入库'} · {row['status']} · {format_local_timestamp(row['created_at'])}": int(row["id"])
            for row in rows
        }
        values = list(self.incremental_batch_ids)
        self.incremental_batch.configure(values=values)
        if values and self.incremental_batch.get() not in self.incremental_batch_ids:
            self.incremental_batch.set(values[0])
        self.refresh_incremental_matches()

    def refresh_incremental_matches(self) -> None:
        if not hasattr(self, "incremental_matches"):
            return
        self.incremental_matches.delete(*self.incremental_matches.get_children())
        self.incremental_match_rows = {}
        batch_id = self.incremental_batch_ids.get(self.incremental_batch.get())
        if batch_id is None:
            return
        for row in self.database.list_incremental_matches(batch_id, self.config.matching.display_similarity_threshold):
            self.incremental_match_rows[str(row["id"])] = row
            self.incremental_matches.insert("", "end", iid=str(row["id"]), values=(row["source_path"], row["project_path"],
                f"{row['similarity']:.1%}", row["duplicate_type"], row["evidence"]))

    def _selected_incremental_row(self):
        selected = self.incremental_matches.selection()
        return self.incremental_match_rows.get(selected[0]) if selected else None

    def open_incremental_folder(self, project_side: bool) -> None:
        row = self._selected_incremental_row()
        if not row:
            messagebox.showinfo("提示", "请先选择一条批次结果"); return
        path = str(row["project_path" if project_side else "source_path"])
        if sys.platform == "win32": subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else: subprocess.Popen(["xdg-open", str(Path(path).parent)])

    def recycle_incremental_source(self) -> None:
        row = self._selected_incremental_row()
        if not row:
            messagebox.showinfo("提示", "请先选择一条批次结果"); return
        path = Path(row["source_path"])
        if not messagebox.askyesno("确认移入回收站", f"将外部新增文件移入 Windows 回收站？\n\n{path}\n\n不会永久删除。"):
            return
        try:
            self.recycle_bin_service.recycle(path, int(row["source_media_id"]))
        except Exception as exc:
            messagebox.showerror("移入回收站失败", str(exc)); return
        self.refresh_all()

    def create_project(self) -> None:
        name = simpledialog.askstring("新建扫描项目", "请输入项目名称：", parent=self.root)
        if not name: return
        selected = filedialog.askdirectory(title="选择项目的绝对路径")
        if not selected: return
        try:
            self.database.create_project(name, Path(selected))
        except (ValueError, sqlite3.IntegrityError) as exc:
            messagebox.showerror("无法创建项目", f"项目名称或路径已被使用，或路径无效。\n{exc}")
            return
        self.refresh_projects()

    def rename_project(self) -> None:
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择要重命名的项目")
            return
        project = self.database.get_project(project_id)
        if not project:
            messagebox.showerror("无法重命名", "项目不存在或已被删除")
            return
        name = simpledialog.askstring("重命名项目", "请输入新的项目名称：",
                                      initialvalue=str(project["name"]), parent=self.root)
        if name is None:
            return
        try:
            self.database.rename_project(project_id, name)
        except ValueError as exc:
            messagebox.showerror("无法重命名", str(exc))
            return
        if self.active_project_id == project_id:
            self.active_project_name = name.strip()
        self.refresh_projects()
        if self.project_page.projects.exists(str(project_id)):
            self.project_page.projects.selection_set(str(project_id))
            self.project_page.projects.focus(str(project_id))
        self.refresh_incremental_batches()

    def relocate_project(self, project_id: int | None = None) -> bool:
        project_id = project_id or self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目")
            return False
        selected = filedialog.askdirectory(title="重新选择项目的绝对路径")
        if not selected: return False
        try:
            self.database.update_project_path(project_id, Path(selected))
        except (ValueError, sqlite3.IntegrityError) as exc:
            messagebox.showerror("无法更新路径", str(exc)); return False
        self.refresh_projects(); return True

    def delete_project(self, project_id: int | None = None, confirm: bool = True) -> None:
        project_id = project_id or self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        if not project: return
        if confirm and not messagebox.askyesno("删除项目记录", f"确定删除项目“{project['name']}”及其数据库信息吗？\n不会删除磁盘上的任何文件。"):
            return
        self.database.delete_project(project_id); self.refresh_all()

    def scan_selected_project(self) -> None:
        if not self._commit_similarity_threshold(False):
            messagebox.showerror("相似度阈值无效", "请输入 50 到 100 之间的数字。")
            return
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        self.active_project_id = project_id; self.active_project_name = str(project["name"])
        self.project_page.status_var.set(f"正在启动项目扫描：{self.active_project_name}")
        self.style.configure("ProjectStatus.TLabel", foreground="#38bdf8")
        self.database.set_project_scan_state(project_id, "scanning", done=0, total=0, current_path="正在启动")
        self.scanner.controller.resume()
        self._background(self.project_page, lambda progress: self.scanner.scan_project(project_id, progress))

    def add_paths_to_selected_project(self, folder: bool) -> None:
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        if not project:
            return
        if folder:
            paths = MultiFolderDialog(self.root, "选择已经手动放入项目目录的文件夹（可多选）",
                                      Path(project["path"])).show()
        else:
            paths = [Path(value) for value in filedialog.askopenfilenames(
                title="选择已经手动放入项目目录的文件", initialdir=project["path"])]
        if not paths:
            return
        try:
            self.scanner.validate_add_paths(project_id, paths)
        except (OSError, ValueError) as exc:
            messagebox.showerror("不能新增到项目", str(exc)); return
        if not messagebox.askyesno("确认新增项目文件",
            f"将扫描所选的 {len(paths)} 个路径并追加到项目“{project['name']}”。\n\n"
            "软件不会复制、移动或删除任何文件，项目中其他文件也不会受影响。"):
            return
        self.active_project_id = project_id; self.active_project_name = str(project["name"])
        self.scanner.controller.resume()
        self._background(self.project_page, lambda progress: self.scanner.add_paths_to_project(project_id, paths, progress))

    def remove_paths_from_selected_project(self, folder: bool) -> None:
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        if not project:
            return
        if folder:
            paths = MultiFolderDialog(self.root, "选择要从项目移入回收站的文件夹（可多选）",
                                      Path(project["path"])).show()
        else:
            paths = [Path(value) for value in filedialog.askopenfilenames(
                title="选择要从项目移入回收站的文件（可多选）", initialdir=project["path"])]
        if not paths:
            return
        try:
            _root, selected = self.recycle_bin_service.prepare_project_paths(project_id, paths)
            targets = [item.path for item in selected]
        except (OSError, ValueError) as exc:
            messagebox.showerror("不能从项目删除", str(exc)); return
        preview = "\n".join(str(path) for path in targets[:8])
        if len(targets) > 8: preview += f"\n……以及另外 {len(targets) - 8} 项"
        if not messagebox.askyesno("确认移入 Windows 回收站",
            f"将以下 {len(targets)} 个文件或文件夹移入系统回收站，并清除其媒体库数据？\n\n{preview}\n\n"
            "不会永久删除；移动失败的内容不会清除数据库记录。"):
            return
        self.active_project_id = project_id; self.active_project_name = str(project["name"])
        self.project_page.status_var.set(f"正在从项目“{project['name']}”移入回收站…")
        self._background(self.project_page, lambda progress: self.recycle_bin_service.recycle_project_paths(
            project_id, targets, progress, expected_versions=[item.version for item in selected]))

    def add_project_exclusions(self, folder: bool) -> None:
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        if not project:
            return
        if folder:
            paths = MultiFolderDialog(self.root, "选择不参与扫描的项目内文件夹（可多选）",
                                      Path(project["path"])).show()
        else:
            paths = [Path(value) for value in filedialog.askopenfilenames(
                title="选择不参与扫描的项目内文件（可多选）", initialdir=project["path"])]
        if not paths:
            return
        try:
            count = self.scanner.add_project_exclusions(project_id, paths, "folder" if folder else "file")
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法添加排除项", str(exc)); return
        messagebox.showinfo("排除项已保存", f"已为项目“{project['name']}”保存 {count} 个排除项。\n下次扫描时生效。")

    def manage_project_exclusions(self) -> None:
        project_id = self.project_page.selected_id()
        if project_id is None:
            messagebox.showinfo("提示", "请先选择项目"); return
        project = self.database.get_project(project_id)
        if not project:
            return
        window = tk.Toplevel(self.root)
        window.title(f"管理排除项 — {project['name']}")
        window.geometry("760x420")
        window.transient(self.root)
        frame = ttk.Frame(window, padding=12); frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="以下文件和文件夹不会参与该项目的全量或追加扫描。",
                  foreground="#7dd3fc").pack(anchor="w", pady=(0, 8))
        list_frame = ttk.Frame(frame); list_frame.pack(fill="both", expand=True)
        listing = tk.Listbox(list_frame, selectmode="extended", bg="#151b23", fg="#e5e7eb",
                             selectbackground="#2563eb", activestyle="none")
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scrollbar.set)
        listing.pack(side="left", fill="both", expand=True); scrollbar.pack(side="right", fill="y")
        row_ids: list[int] = []

        def refresh() -> None:
            listing.delete(0, "end"); row_ids.clear()
            root = Path(project["path"])
            for row in self.database.list_project_exclusions(project_id):
                label = "文件夹" if row["path_type"] == "folder" else "文件"
                listing.insert("end", f"[{label}] {root / row['relative_path']}")
                row_ids.append(int(row["id"]))

        def remove_selected() -> None:
            indices = list(listing.curselection())
            if not indices:
                messagebox.showinfo("提示", "请选择要取消排除的条目", parent=window); return
            if not messagebox.askyesno("取消排除", f"确定取消选中的 {len(indices)} 个排除项吗？\n不会修改磁盘文件。",
                                       parent=window):
                return
            self.database.remove_project_exclusions(project_id, [row_ids[index] for index in indices])
            refresh()

        buttons = ttk.Frame(frame); buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="取消排除选中项", command=remove_selected).pack(side="left")
        ttk.Button(buttons, text="关闭", command=window.destroy).pack(side="right")
        refresh()
        window.grab_set()

    def pause_project_scan(self) -> None:
        if self.active_project_id is None:
            messagebox.showinfo("暂停扫描", "当前没有正在扫描的项目"); return
        self.scanner.controller.pause()
        estimate = self.task_etas.get(self.project_page)
        if estimate:
            estimate.pause()
        self.database.set_project_scan_state(self.active_project_id, "paused")
        project = self.database.get_project(self.active_project_id)
        if project and project["current_job_id"]:
            self.database.update_job(int(project["current_job_id"]), "paused")
        eta_text = f"；暂停前预计剩余：{estimate.last_text}" if estimate else ""
        self.project_page.status_var.set(
            f"已暂停项目：{self.active_project_name}（正在处理的 FFmpeg 单元会安全收尾{eta_text}）")
        self.style.configure("ProjectStatus.TLabel", foreground="#fbbf24")
        self._update_active_project_row(None, None, None, "paused")

    def resume_project_scan(self) -> None:
        if self.active_project_id is not None:
            self.scanner.controller.resume()
            if estimate := self.task_etas.get(self.project_page):
                estimate.resume()
            self.database.set_project_scan_state(self.active_project_id, "scanning")
            project = self.database.get_project(self.active_project_id)
            if project and project["current_job_id"]:
                self.database.update_job(int(project["current_job_id"]), "running")
            self.project_page.status_var.set(f"已恢复项目：{self.active_project_name}，等待下一处理进度…")
            self.style.configure("ProjectStatus.TLabel", foreground="#38bdf8")
            self._update_active_project_row(None, None, None, "scanning")
            return
        selected_project_id = self.project_page.selected_id()
        jobs = [row for row in self.database.resumable_jobs()
                if row["project_id"] is not None or (row["target_project_id"] is not None and row["mode"] == "project_add")]
        if selected_project_id is not None:
            jobs = [row for row in jobs
                    if int(row["project_id"] or row["target_project_id"]) == selected_project_id]
        if not jobs:
            if selected_project_id is None:
                messagebox.showinfo("无法恢复", "没有找到可恢复的项目扫描任务。\n请先选择项目后再试。")
                self.project_page.status_var.set("没有可恢复的项目扫描任务")
                return
            project = self.database.get_project(selected_project_id)
            if not project or not Path(project["path"]).is_dir():
                messagebox.showerror("无法恢复", "所选项目不存在或项目路径当前离线。")
                return
            restart = messagebox.askyesno(
                "没有可恢复的检查点",
                "该项目没有处于暂停状态的历史任务。旧版本可能已在退出时将任务标记为取消。\n\n"
                "是否重新启动一次全量扫描？已经成功提取且未变化的文件会直接跳过，不会重新提取特征。",
            )
            if restart:
                self.scan_selected_project()
            return
        job = jobs[-1]; saved_project_id = job["project_id"] or job["target_project_id"]
        project = self.database.get_project(int(saved_project_id))
        if not project:
            self.project_page.status_var.set("恢复失败：原项目记录不存在"); return
        self.active_project_id = int(project["id"]); self.active_project_name = str(project["name"])
        self.scanner.controller.resume()
        self.database.set_project_scan_state(self.active_project_id, "scanning", job_id=int(job["id"]))
        self.style.configure("ProjectStatus.TLabel", foreground="#38bdf8")
        self._background(self.project_page, lambda progress: self.scanner.resume_job(int(job["id"]), progress))

    def pause_task(self, page: TaskPage) -> None:
        if self.active_page is not page:
            return
        self.scanner.controller.pause()
        if estimate := self.task_etas.get(page):
            estimate.pause()
            page.status_var.set(f"已暂停　恢复后继续估算（暂停前预计剩余：{estimate.last_text}）")

    def cancel_project_scan(self) -> None:
        if self.active_project_id is None:
            messagebox.showinfo("取消扫描", "当前没有正在扫描的项目"); return
        self.scanner.controller.cancel()
        self.database.set_project_scan_state(self.active_project_id, "cancelling")
        self.project_page.status_var.set(f"正在取消项目：{self.active_project_name}，等待当前文件安全结束…")
        self.style.configure("ProjectStatus.TLabel", foreground="#fb923c")
        self._update_active_project_row(None, None, None, "cancelling")

    def _update_active_project_row(self, done: int | None, total: int | None, current: str | None, state: str) -> None:
        if self.active_project_id is None:
            return
        item_id = str(self.active_project_id)
        if not self.project_page.projects.exists(item_id):
            self.refresh_projects(); return
        values = list(self.project_page.projects.item(item_id, "values"))
        values[3] = project_state_text(state)
        if done is not None and total is not None: values[4] = f"{done:,}/{total:,}"
        if current is not None: values[5] = current
        self.project_page.projects.item(item_id, values=values, tags=(state,))

    def validate_project_paths(self) -> None:
        for project in list(self.database.list_projects()):
            if Path(project["path"]).is_dir():
                if not project["is_online"]: self.database.set_project_online(int(project["id"]), True)
                continue
            project_id = int(project["id"]); self.database.set_project_online(project_id, False)
            relocate = messagebox.askyesno("项目路径不存在",
                f"项目“{project['name']}”的路径不存在：\n{project['path']}\n\n选择“是”重新指定路径；选择“否”删除该项目的数据库记录（不会删除媒体文件）。")
            if relocate:
                self.relocate_project(project_id)
            else:
                self.delete_project(project_id, confirm=False)
        self.refresh_projects()

    def refresh_results(self) -> None:
        selected = self.results.selection()
        vertical_view = self.results.yview()
        horizontal_view = self.results.xview()
        open_group_keys = {
            self.result_group_keys[item]
            for item in self.results.get_children()
            if hasattr(self, "result_group_keys") and item in self.result_group_keys
            and bool(self.results.item(item, "open"))
        }
        self.results.delete(*self.results.get_children())
        threshold = self.config.matching.display_similarity_threshold
        self.results_threshold_var.set(f"当前生效阈值：{threshold:.0%}（exact 始终显示）")
        rows = self.database.list_matches(minimum_similarity=threshold)
        self.result_match_count = len(rows)
        self.result_group_keys: dict[str, tuple[str, str]] = {}

        def insert_match(row, parent: str = "") -> None:
            self.results.insert(parent, "end", iid=f"match:{row['id']}", values=(
                format_local_timestamp(row["updated_at"]), row["similarity_level"],
                f"{row['similarity']:.1%}", row["duplicate_type"], row["left_path"],
                row["right_path"], row["evidence"]))

        if self.results_view_mode.get() == "grouped":
            self.results.configure(show="tree headings")
            self.results.column("#0", width=190, minwidth=130, stretch=True)
            for index, (key, group_rows) in enumerate(group_matches_by_folder(rows).items()):
                parent = f"group:{index}"
                newest = group_rows[0]
                highest = max(float(row["similarity"]) for row in group_rows)
                levels = sorted({str(row["similarity_level"]) for row in group_rows})
                self.results.insert("", "end", iid=parent, text=f"{len(group_rows)} 条重复记录",
                    open=key in open_group_keys, values=(format_local_timestamp(newest["updated_at"]),
                    " / ".join(levels), f"最高 {highest:.1%}", f"聚合组（{len(group_rows)} 条）",
                    key[0], key[1], "单击或双击展开具体重复条目"))
                self.result_group_keys[parent] = key
                for row in group_rows:
                    insert_match(row, parent)
        else:
            self.results.configure(show="headings")
            self.results.column("#0", width=0, minwidth=0, stretch=False)
            for row in rows:
                insert_match(row)
        if selected and self.results.exists(selected[0]):
            self.results.selection_set(selected[0])
        if vertical_view:
            self.root.after_idle(lambda value=vertical_view[0]: self.results.yview_moveto(value))
        if horizontal_view:
            self.root.after_idle(lambda value=horizontal_view[0]: self.results.xview_moveto(value))

    def refresh_quarantine(self) -> None:
        self.quarantine_tree.delete(*self.quarantine_tree.get_children())
        for row in self.database.list_quarantine():
            self.quarantine_tree.insert("", "end", iid=str(row["id"]), values=(row["original_path"], row["quarantine_path"],
                row["status"], format_local_timestamp(row["operation_at"]), row["note"] or ""))

    def refresh_errors(self) -> None:
        self.errors.delete(*self.errors.get_children())
        rows = self.database.list_error_events(1000, resolved=False)
        for row in rows:
            path = self.database.resolve_error_event_path(row)
            self.errors.insert("", "end", iid=str(row["id"]), values=(
                row["scan_job_id"] or "", f"{row['category']} / {row['stage'] or row['operation']}",
                str(path) if path else "", row["error_type"], row["message"]))

    def _selected_path(self) -> str | None:
        if self._selected_match_id() is None:
            return None
        selection = self.results.selection()
        values = self.results.item(selection[0], "values")
        return str(values[5] if self.results.identify_column(self.results.winfo_pointerx() - self.results.winfo_rootx()) == "#6" else values[4])

    def _selected_pair_paths(self) -> tuple[str, str] | None:
        selection = self.results.selection()
        if not selection or self._selected_match_id() is None:
            return None
        values = self.results.item(selection[0], "values")
        return str(values[4]), str(values[5])

    def _selected_match_id(self) -> int | None:
        selection = self.results.selection()
        if not selection or not selection[0].startswith("match:"):
            return None
        try:
            return int(selection[0].split(":", 1)[1])
        except ValueError:
            return None

    def _selected_match_detail(self):
        match_id = self._selected_match_id()
        return self.database.get_match(match_id) if match_id is not None else None

    def _toggle_result_group(self, event) -> str | None:
        item = self.results.identify_row(event.y)
        if item.startswith("group:"):
            self.results.item(item, open=not bool(self.results.item(item, "open")))
            self.results.selection_set(item)
            self.results.focus(item)
            return "break"
        if item.startswith("match:"):
            self.results.selection_set(item)
            self.results.focus(item)
            self.load_preview(False)
            return "break"
        return None

    def _result_selected(self) -> None:
        selection = self.results.selection()
        if selection and selection[0].startswith("group:"):
            values = self.results.item(selection[0], "values")
            self.preview_request_id += 1
            self.preview_photos = []
            self.preview_a.configure(image="", text="聚合组：请选择展开后的具体条目")
            self.preview_b.configure(image="", text="聚合组：请选择展开后的具体条目")
            self.preview_caption_a.configure(text=f"文件夹 A：\n{values[4]}")
            self.preview_caption_b.configure(text=f"文件夹 B：\n{values[5]}")
            self.match_detail_var.set(f"该文件夹组合包含 {len(self.results.get_children(selection[0]))} 条重复记录")
            return
        self.load_preview(self.config.privacy.blur_previews)
        detail = self._selected_match_detail()
        if not detail:
            self.match_detail_var.set(""); return
        metrics = []
        if detail["coverage_ratio"] is not None: metrics.append(f"覆盖率 {detail['coverage_ratio']:.0%}")
        if detail["time_scale_ratio"] is not None: metrics.append(f"时间缩放 {detail['time_scale_ratio']:.3f}")
        if detail["average_frame_similarity"] is not None: metrics.append(f"平均帧相似度 {detail['average_frame_similarity']:.0%}")
        if detail["local_inlier_count"] is not None: metrics.append(f"RANSAC 内点 {detail['local_inlier_count']} / {detail['local_inlier_ratio']:.0%}")
        if detail["overlap_ratio"] is not None: metrics.append(f"重叠 {detail['overlap_ratio']:.0%}")
        recommended_side = ("A" if detail["recommendation_media_id"] == detail["left_media_id"] else
                            "B" if detail["recommendation_media_id"] == detail["right_media_id"] else "人工选择")
        metrics.append(f"推荐保留 {recommended_side}：{detail['recommendation_reason'] or '两者接近，人工判断'}")
        self.match_detail_var.set("　|　".join(metrics))

    def show_comparison(self) -> None:
        detail = self._selected_match_detail()
        if not detail: return
        try:
            if detail["left_type"] == "video": VideoCompareDialog(self.root, detail)
            else: ImageCompareDialog(self.root, detail)
        except Exception as exc:
            messagebox.showerror("无法打开对比", str(exc))

    def quarantine_selected(self) -> None:
        path = self._selected_path()
        if not path: return
        if not messagebox.askyesno("确认移入隔离区", f"将以下文件移动到安全隔离区？\n\n{path}\n\n可在“隔离区”页面恢复，不会永久删除。"):
            return
        with self.database.connect() as con:
            row = con.execute("SELECT id FROM media_item WHERE path=?", (path,)).fetchone()
        try:
            self.quarantine_service.quarantine(Path(path), int(row["id"]) if row else None)
        except Exception as exc:
            messagebox.showerror("隔离失败", str(exc)); return
        self.refresh_all(); messagebox.showinfo("隔离完成", "文件已安全移动，可在隔离区恢复。")

    def restore_quarantine(self) -> None:
        selected = self.quarantine_tree.selection()
        if not selected: return
        if not messagebox.askyesno("确认恢复", "恢复所选文件到原目录？如果同名文件已存在，将使用安全的新名称。"):
            return
        try:
            target = self.quarantine_service.restore(int(selected[0]))
        except Exception as exc:
            messagebox.showerror("恢复失败", str(exc)); return
        self.refresh_all(); messagebox.showinfo("恢复完成", str(target))

    def show_audit(self) -> None:
        window = tk.Toplevel(self.root); window.title("文件操作审计日志"); window.geometry("980x480")
        tree = ttk.Treeview(window, columns=("time", "action", "source", "target", "result"), show="headings")
        for key, title, width in zip(("time", "action", "source", "target", "result"), ("时间", "操作", "源路径", "目标路径", "结果"), (150, 90, 300, 300, 120)):
            tree.heading(key, text=title); tree.column(key, width=width, stretch=key in {"source", "target"})
        tree.pack(fill="both", expand=True)
        with self.database.connect() as con: rows = list(con.execute("SELECT * FROM file_audit_log ORDER BY id DESC LIMIT 2000"))
        for row in rows: tree.insert("", "end", values=(format_local_timestamp(row["created_at"]), row["action"], row["source_path"], row["destination_path"] or "",
            "成功" if row["success"] else f"失败：{row['error_message'] or ''}"))

    def load_preview(self, blurred: bool) -> None:
        detail = self._selected_match_detail()
        if not detail:
            return
        self.preview_request_id += 1
        request_id = self.preview_request_id
        self.preview_photos = []
        self.preview_a.configure(image="", text="正在生成文件 A 缩略图…")
        self.preview_b.configure(image="", text="正在生成文件 B 缩略图…")

        def video_time(side: str) -> int | None:
            if detail[f"{side}_type"] != "video":
                return None
            start = detail[f"{side}_start_ms"]
            end = detail[f"{side}_end_ms"]
            if start is not None:
                return max(0, int((start + end) / 2 if end is not None else start))
            duration = detail[f"{side}_duration"]
            return max(0, int(duration or 0) // 3)

        def generate() -> None:
            left_path, right_path = Path(detail["left_path"]), Path(detail["right_path"])
            results: list[tuple[Path | None, str | None]] = []
            for path, timestamp in ((left_path, video_time("left")), (right_path, video_time("right"))):
                try:
                    results.append((self.cache.get(path, size=(280, 210), blurred=blurred,
                                                   timestamp_ms=timestamp), None))
                except Exception as exc:
                    results.append((None, str(exc)))
            self.events.put(("previews", (request_id, results[0], results[1],
                f"文件 A：\n{left_path}", f"文件 B：\n{right_path}")))

        threading.Thread(target=generate, daemon=True, name="thumbnail-preview").start()

    def hide_preview(self) -> None:
        self.preview_request_id += 1
        self.preview_photos = []
        self.preview_a.configure(image="", text="文件 A 预览已隐藏")
        self.preview_b.configure(image="", text="文件 B 预览已隐藏")

    def copy_path(self) -> None:
        if path := self._selected_path(): self.root.clipboard_clear(); self.root.clipboard_append(path)

    def open_file(self) -> None:
        if path := self._selected_path(): os.startfile(path) if sys.platform == "win32" else subprocess.Popen(["xdg-open", path])

    def open_folders(self) -> None:
        pair = self._selected_pair_paths()
        if not pair:
            return
        opened_directories: set[str] = set()
        for path in pair:
            directory_key = os.path.normcase(os.path.abspath(str(Path(path).parent)))
            if directory_key in opened_directories:
                continue
            opened_directories.add(directory_key)
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.Popen(["xdg-open", str(Path(path).parent)])

    def open_side_folder(self, side: str) -> None:
        pair = self._selected_pair_paths()
        if not pair:
            messagebox.showinfo("提示", "请先选择一条重复记录")
            return
        path = pair[0 if side == "A" else 1]
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            subprocess.Popen(["xdg-open", str(Path(path).parent)])

    def recycle_side(self, side: str) -> None:
        if self.batch_recycle_running:
            messagebox.showinfo("正在处理", "上一批文件仍在移入回收站，请稍候。")
            return
        match_ids = self._selected_match_ids_for_batch()
        if not match_ids:
            messagebox.showinfo("提示", "请先选择一个或多个重复文件条目或文件夹聚合组")
            return
        prefix = "left" if side == "A" else "right"
        entries: dict[int, Path] = {}
        for match_id in match_ids:
            detail = self.database.get_match(match_id)
            if detail:
                entries.setdefault(int(detail[f"{prefix}_media_id"]), Path(detail[f"{prefix}_path"]))
        if not entries:
            messagebox.showinfo("提示", "所选内容中没有仍然存在的重复文件记录")
            return
        paths = list(entries.values())
        preview = "\n".join(str(path) for path in paths[:8])
        if len(paths) > 8:
            preview += f"\n……以及另外 {len(paths) - 8} 个文件"
        if not messagebox.askyesno(
            f"确认批量删除文件 {side}",
            f"将所选重复记录对应的 {len(paths)} 个文件 {side} 移入 Windows 回收站，并清除媒体库数据？\n\n"
            f"{preview}\n\n如果选择的是文件夹聚合组，只会删除组内对应侧的重复文件，不会删除文件夹。",
        ):
            return
        self.batch_recycle_running = True
        self.recycle_a_button.configure(state="disabled")
        self.recycle_b_button.configure(state="disabled")

        def run() -> None:
            result = self.recycle_bin_service.recycle_many(
                [(path, media_id) for media_id, path in entries.items()])
            self.events.put(("batch_recycle", (side, result)))

        threading.Thread(target=run, name="batch-recycle", daemon=True).start()

    def _selected_match_ids_for_batch(self) -> list[int]:
        match_ids: list[int] = []
        seen: set[int] = set()
        for item in self.results.selection():
            candidates = self.results.get_children(item) if item.startswith("group:") else (item,)
            for candidate in candidates:
                if not candidate.startswith("match:"):
                    continue
                try:
                    match_id = int(candidate.split(":", 1)[1])
                except ValueError:
                    continue
                if match_id not in seen:
                    seen.add(match_id); match_ids.append(match_id)
        return match_ids

    def ignore_pair(self) -> None:
        detail = self._selected_match_detail()
        if not detail:
            messagebox.showinfo("提示", "请先选择聚合组中的一条具体重复记录")
            return
        ids = sorted((int(detail["left_media_id"]), int(detail["right_media_id"])))
        with self.database.transaction() as con:
            con.execute("INSERT OR IGNORE INTO ignore_pair(left_media_id,right_media_id,reason) VALUES (?,?,'user_not_duplicate')", ids)
            con.execute("DELETE FROM duplicate_match WHERE left_media_id=? AND right_media_id=?", ids)
        self.refresh_results()

    def delete_selected_match(self) -> None:
        match_id = self._selected_match_id()
        if match_id is None:
            messagebox.showinfo("提示", "请先选择聚合组中的一条具体重复记录")
            return
        if not messagebox.askyesno("清理选中记录", "确定只清理选中的重复判定记录吗？\n不会删除或移动任何媒体文件。"):
            return
        self.database.delete_match(match_id)
        self.hide_preview(); self.match_detail_var.set(""); self.refresh_results(); self._refresh_dashboard_counts()

    def clear_all_matches(self) -> None:
        count = getattr(self, "result_match_count", 0)
        if count == 0:
            messagebox.showinfo("提示", "当前没有重复记录需要清理")
            return
        if not messagebox.askyesno("一键清空重复记录", f"确定清空全部重复判定记录吗？\n当前列表显示 {count} 条。\n\n不会删除或移动任何媒体文件。"):
            return
        removed = self.database.clear_matches()
        self.hide_preview(); self.match_detail_var.set(""); self.refresh_results(); self._refresh_dashboard_counts()
        messagebox.showinfo("清理完成", f"已清理 {removed} 条重复判定记录。")

    def _refresh_dashboard_counts(self) -> None:
        with self.database.connect() as con:
            media = con.execute("SELECT COUNT(*),COALESCE(SUM(file_size),0) FROM media_item").fetchone()
            matches = con.execute("SELECT COUNT(*) FROM duplicate_match").fetchone()[0]
            pending = con.execute("SELECT COUNT(*) FROM media_item WHERE scan_status='pending'").fetchone()[0]
            failed = con.execute("SELECT COUNT(*) FROM media_item WHERE scan_status='error'").fetchone()[0]
        self.dashboard_var.set(f"媒体库：{media[0]:,} 个文件 · {format_size(media[1])}\n疑似重复：{matches:,} 对\n"
                               f"待处理：{pending:,}\n失败：{failed:,}")

    def retry_selected_error(self) -> None:
        selection = self.errors.selection()
        if not selection: return
        job = self.errors.item(selection[0], "values")[0]
        if job: self._background(self.incremental_page, lambda _progress: self.scanner.retry_errors(int(job)))

    def open_error_folder(self) -> None:
        selection = self.errors.selection()
        if not selection:
            messagebox.showinfo("提示", "请先选择一条错误记录")
            return
        values = self.errors.item(selection[0], "values")
        if len(values) < 3 or not values[2]:
            messagebox.showerror("无法定位", "该错误记录没有可用的文件路径。")
            return
        path = Path(str(values[2]))
        try:
            command, selected_file = reveal_in_folder_command(path)
            subprocess.Popen(command)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法打开所在文件夹", str(exc))
            return
        if not selected_file:
            messagebox.showwarning("文件已不存在", f"原文件已被移动或删除，已打开最近存在的父目录：\n{command[-1]}")

    def delete_selected_error(self) -> None:
        selection = self.errors.selection()
        if not selection:
            messagebox.showinfo("提示", "请先选择一条错误记录"); return
        if messagebox.askyesno("删除错误记录", "只删除选中的错误记录？不会修改媒体文件。"):
            self.database.delete_error_event(int(selection[0])); self.refresh_errors()

    def resolve_selected_error(self) -> None:
        selection = self.errors.selection()
        if not selection:
            messagebox.showinfo("提示", "请先选择一条错误记录"); return
        self.database.set_error_resolved(int(selection[0]), True)
        self.refresh_errors()

    def clear_all_errors(self) -> None:
        if not messagebox.askyesno("清理错误记录", "确定清理全部已解决记录吗？不会修改媒体文件。"):
            return
        count = self.database.clear_resolved_error_events(); self.refresh_errors()
        messagebox.showinfo("完成", f"已清理 {count} 条已解决记录。")

    def apply_settings(self) -> None:
        self.config.scan.image_workers = self.image_workers.get(); self.config.scan.video_workers = self.video_workers.get()
        self.config.thumbnail.max_size_mb = self.cache_mb.get(); self.cache.max_bytes = self.cache_mb.get() * 1024 * 1024
        self.config.privacy.blur_previews = self.blur_var.get(); self.config.privacy.clear_thumbnails_on_exit = self.clear_exit_var.get()
        self.config.matching.compare_same_directory_files = self.same_directory_var.get()
        if not self._commit_similarity_threshold(True):
            return
        messagebox.showinfo("设置", "设置已保存")

    def _commit_similarity_threshold(self, notify: bool = False) -> bool:
        try:
            percent = float(self.similarity_percent.get())
        except (ValueError, tk.TclError):
            self.similarity_percent.set(self.config.matching.display_similarity_threshold * 100)
            if notify: messagebox.showerror("相似度阈值无效", "请输入 50 到 100 之间的数字。")
            return False
        if not 50 <= percent <= 100:
            self.similarity_percent.set(self.config.matching.display_similarity_threshold * 100)
            if notify: messagebox.showerror("相似度阈值无效", "请输入 50 到 100 之间的数字。")
            return False
        self.config.matching.display_similarity_threshold = percent / 100.0
        self.config.save()
        if hasattr(self, "results"):
            self.refresh_results(); self.refresh_incremental_matches(); self._refresh_dashboard_counts()
        return True

    def clear_cache(self) -> None:
        self.cache.clear(); messagebox.showinfo("完成", "缩略图缓存已清理")

    def clear_all_app_data(self) -> None:
        if self.active_page is not None or self.batch_recycle_running:
            messagebox.showwarning("无法清除", "当前有扫描或回收站任务正在运行，请先等待任务结束。")
            return
        try:
            self.app_data_reset_service.ensure_can_clear()
        except Exception as exc:
            messagebox.showerror("无法清除应用数据", str(exc)); return
        if not messagebox.askyesno("危险操作：清除所有应用数据",
            "这将永久清除：\n\n数据库、项目定义、全部特征、重复结果、忽略规则、错误、审计、"
            "缩略图、日志和配置。\n\n不会删除扫描目录中的原始图片和视频。\n清除后程序将关闭。是否继续？"):
            return
        confirmation = simpledialog.askstring("最终确认", "请输入“清除所有数据”以继续：", parent=self.root)
        if confirmation != "清除所有数据":
            messagebox.showinfo("已取消", "确认文字不匹配，未清除任何数据。")
            return
        self.scanner.controller.cancel()
        self.database.close()
        logging.shutdown()
        try:
            summary = self.app_data_reset_service.clear_all()
        except Exception as exc:
            messagebox.showerror("清除失败", str(exc)); return
        messagebox.showinfo("清除完成",
            f"已清除全部应用数据（{summary.removed_files} 个数据文件，"
            f"{summary.removed_directories} 个数据目录）。\n程序现在关闭，重新启动后将创建空数据库。")
        self.root.destroy()

    def close(self) -> None:
        if self.batch_recycle_running:
            messagebox.showwarning("暂时无法退出", "正在批量将文件移入回收站，请等待操作完成后再退出。")
            return
        if self.active_page is not None:
            self.scanner.controller.suspend()
            if self.active_project_id is not None:
                project = self.database.get_project(self.active_project_id)
                if project and project["current_job_id"]:
                    self.database.update_job(int(project["current_job_id"]), "paused")
                self.database.set_project_scan_state(self.active_project_id, "paused")
        else:
            self.scanner.controller.cancel()
        self.database.close()
        if self.config.privacy.clear_thumbnails_on_exit: self.cache.clear()
        self.root.destroy()
