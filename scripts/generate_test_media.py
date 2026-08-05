from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageOps


def generate(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    base = Image.new("RGB", (960, 640), "#172a3a")
    draw = ImageDraw.Draw(base)
    draw.rectangle((80, 80, 880, 560), fill="#f4d35e", outline="white", width=12)
    draw.ellipse((210, 120, 650, 560), fill="#2ec4b6", outline="#102a43", width=16)
    draw.text((90, 590), "MediaDedup offline test", fill="white")
    base.save(output / "base.png")
    base.save(output / "recompressed.jpg", quality=55)
    base.resize((480, 320)).save(output / "resized.jpg", quality=85)
    base.save(output / "converted.webp", quality=80)
    ImageOps.expand(base, border=40, fill="white").save(output / "border.png")
    base.crop((30, 25, 930, 615)).save(output / "cropped.png")
    ImageEnhance.Color(base).enhance(1.08).save(output / "color-adjusted.jpg", quality=88)
    marked = base.copy(); marked_draw = ImageDraw.Draw(marked)
    marked_draw.rectangle((650, 500, 930, 620), fill="white"); marked_draw.text((675, 545), "WATERMARK", fill="black")
    marked.save(output / "watermarked.jpg", quality=88)
    ImageOps.expand(base, border=(50, 35, 50, 35), fill="black").save(output / "black-border.png")
    base.rotate(4, resample=Image.Resampling.BICUBIC, expand=False).save(output / "rotated.png")
    counterexample = Image.new("RGB", base.size, "white")
    counterexample.paste(base.crop((210, 120, 650, 560)).resize((180, 180)), (720, 30))
    counterexample.save(output / "same-subject-different-scene.png")
    (output / "corrupt.jpg").write_bytes(b"corrupt")
    if shutil_which("ffmpeg"):
        original = output / "video-original.mp4"
        run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=12",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(original)])
        variants = [("video-reencoded.mp4", None, "12", "640:360"), ("video-resized.mp4", None, "12", "320:180"),
                    ("video-trimmed.mp4", "1.5", "9", "640:360"), ("video-inner-clip.mp4", "4", "3", "640:360")]
        for name, start, duration, scale in variants:
            command = ["ffmpeg", "-y", "-v", "error"]
            if start: command += ["-ss", start]
            command += ["-i", str(original), "-t", duration, "-vf", f"scale={scale}", "-c:v", "libx264", "-crf", "28", str(output / name)]
            run(command)
        run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "setpts=1.04*PTS", "-an",
             "-c:v", "libx264", "-preset", "ultrafast", str(output / "video-speed-104.mp4")])
        run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "crop=270:360:185:0,scale=360:640", "-an",
             "-c:v", "libx264", "-preset", "ultrafast", str(output / "video-vertical-crop.mp4")])
        run(["ffmpeg", "-y", "-v", "error", "-i", str(original), "-vf", "tpad=stop_mode=add:stop_duration=3:color=black", "-an",
             "-c:v", "libx264", "-preset", "ultrafast", str(output / "video-added-outro.mp4")])
        (output / "corrupt.mp4").write_bytes(b"corrupt")


def run(command: list[str]) -> None:
    subprocess.run(command, check=True)


def shutil_which(name: str) -> str | None:
    import shutil
    return shutil.which(name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(); parser.add_argument("output", type=Path, nargs="?", default=Path("test-media"))
    generate(parser.parse_args().output)
