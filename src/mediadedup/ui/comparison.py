from __future__ import annotations

import shutil
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageOps, ImageTk

from mediadedup.features.image import load_normalized_image


def load_comparison_image(path: Path | str) -> Image.Image:
    rgb, _width, _height, _animated = load_normalized_image(Path(path), max_side=4096)
    return Image.fromarray(rgb)


def format_time(milliseconds: int | None) -> str:
    seconds = max(0, int(milliseconds or 0)) // 1000
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class ImageCompareDialog:
    def __init__(self, parent: tk.Widget, detail) -> None:
        self.window = tk.Toplevel(parent); self.window.title("图片并排与重叠对比"); self.window.geometry("1120x760")
        self.left = load_comparison_image(detail["left_path"])
        self.right = load_comparison_image(detail["right_path"])
        self.photos: list[ImageTk.PhotoImage] = []
        top = ttk.Frame(self.window, padding=10); top.pack(fill="both", expand=True)
        pair = ttk.Frame(top); pair.pack(fill="both", expand=True)
        for image, path in ((self.left, detail["left_path"]), (self.right, detail["right_path"])):
            column = ttk.Frame(pair); column.pack(side="left", fill="both", expand=True, padx=5)
            shown = image.copy(); shown.thumbnail((510, 300), Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(shown); self.photos.append(photo)
            ttk.Label(column, image=photo).pack(expand=True)
            ttk.Label(column, text=f"{image.width}×{image.height}\n{path}", wraplength=500, justify="center").pack(fill="x")
        ttk.Label(top, text="重叠滑块：向左偏向文件 A，向右偏向文件 B").pack(pady=(10, 2))
        self.overlay_label = ttk.Label(top, anchor="center"); self.overlay_label.pack(fill="both", expand=True)
        self.alpha = tk.DoubleVar(value=50)
        ttk.Scale(top, from_=0, to=100, variable=self.alpha, command=lambda _value: self._render_overlay()).pack(fill="x", padx=80)
        side = "A" if detail["recommendation_media_id"] == detail["left_media_id"] else "B" if detail["recommendation_media_id"] == detail["right_media_id"] else "人工选择"
        recommendation = detail["recommendation_reason"] or "暂无明确推荐，建议人工判断"
        ttk.Label(top, text=f"推荐保留 {side}：{recommendation}", wraplength=1000).pack(pady=8)
        self._render_overlay()

    def _render_overlay(self) -> None:
        size = (620, 360)
        left = ImageOps.fit(self.left, size, Image.Resampling.LANCZOS)
        right = ImageOps.fit(self.right, size, Image.Resampling.LANCZOS)
        blended = Image.blend(left, right, self.alpha.get() / 100.0)
        photo = ImageTk.PhotoImage(blended); self.photos = self.photos[:2] + [photo]
        self.overlay_label.configure(image=photo)


class VideoCompareDialog:
    def __init__(self, parent: tk.Widget, detail) -> None:
        self.detail = detail
        self.players: list[subprocess.Popen] = []
        self.ffplay = shutil.which("ffplay")
        self.window = tk.Toplevel(parent); self.window.title("双视频对比"); self.window.geometry("1050x560")
        frame = ttk.Frame(self.window, padding=14); frame.pack(fill="both", expand=True)
        for side, label in (("left", "视频 A"), ("right", "视频 B")):
            box = ttk.LabelFrame(frame, text=label, padding=10); box.pack(side="left", fill="both", expand=True, padx=6)
            text = (f"{detail[f'{side}_width']}×{detail[f'{side}_height']}  |  "
                    f"{float(detail[f'{side}_fps'] or 0):.2f} fps  |  {int(detail[f'{side}_bitrate'] or 0) // 1000} kbps\n"
                    f"时长 {format_time(detail[f'{side}_duration'])}  |  编码 {detail[f'{side}_codec']}\n{detail[f'{side}_path']}")
            ttk.Label(box, text=text, wraplength=470, justify="left").pack(fill="x")
            ttk.Button(box, text=f"分别播放 {label}", command=lambda s=side: self.play(s, False)).pack(pady=12)
            ttk.Button(box, text="跳转到匹配区间", command=lambda s=side: self.play(s, True)).pack()
        controls = ttk.Frame(self.window, padding=10); controls.pack(fill="x")
        ttk.Button(controls, text="同步播放匹配区间", command=self.sync_play).pack(side="left", padx=4)
        ttk.Button(controls, text="停止两个播放器", command=self.stop).pack(side="left", padx=4)
        completeness = "A 更完整" if int(detail["left_duration"] or 0) > int(detail["right_duration"] or 0) else "B 更完整"
        if int(detail["left_duration"] or 0) == int(detail["right_duration"] or 0): completeness = "两者时长接近"
        side = "A" if detail["recommendation_media_id"] == detail["left_media_id"] else "B" if detail["recommendation_media_id"] == detail["right_media_id"] else "人工选择"
        ttk.Label(controls, text=f"完整度：{completeness}　推荐保留 {side}：{detail['recommendation_reason'] or '人工判断'}").pack(side="left", padx=18)
        self.timeline = tk.Canvas(self.window, height=100, bg="#151b23", highlightthickness=0); self.timeline.pack(fill="x", padx=20, pady=8)
        self.timeline.bind("<Configure>", lambda _event: self.draw_timeline())
        self.window.protocol("WM_DELETE_WINDOW", self.close)

    def draw_timeline(self) -> None:
        self.timeline.delete("all"); width = max(100, self.timeline.winfo_width() - 100)
        for index, side in enumerate(("left", "right")):
            y = 24 + index * 42; duration = max(1, int(self.detail[f"{side}_duration"] or 0))
            start = int(self.detail[f"{side}_start_ms"] or 0); end = int(self.detail[f"{side}_end_ms"] or duration)
            self.timeline.create_text(28, y, text="A" if side == "left" else "B", fill="white")
            self.timeline.create_rectangle(55, y - 8, 55 + width, y + 8, fill="#344150", outline="")
            self.timeline.create_rectangle(55 + width * start / duration, y - 8, 55 + width * end / duration, y + 8,
                                           fill="#21a179", outline="")
            self.timeline.create_text(60, y + 19, anchor="w", text=f"匹配 {format_time(start)}–{format_time(end)}", fill="#cfe8ff")

    def play(self, side: str, match_only: bool) -> None:
        if not self.ffplay:
            messagebox.showerror("无法播放", "未找到 ffplay，请安装完整 FFmpeg 并加入 PATH"); return
        path = self.detail[f"{side}_path"]
        start = int(self.detail[f"{side}_start_ms"] or 0) if match_only else 0
        end = int(self.detail[f"{side}_end_ms"] or 0) if match_only else 0
        command = [self.ffplay, "-window_title", f"MediaDedup 视频 {side.upper()}", "-ss", f"{start / 1000:.3f}"]
        if match_only and end > start: command += ["-t", f"{(end - start) / 1000:.3f}"]
        command += ["-autoexit", path]
        self.players.append(subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    def sync_play(self) -> None:
        self.stop(); self.play("left", True); self.play("right", True)

    def stop(self) -> None:
        for process in self.players:
            if process.poll() is None: process.terminate()
        self.players.clear()

    def close(self) -> None:
        self.stop(); self.window.destroy()
