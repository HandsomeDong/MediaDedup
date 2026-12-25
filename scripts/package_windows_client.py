"""Create and smoke-test the same portable Windows archive locally and in Actions."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sysconfig
import tempfile
import zipfile
from pathlib import Path

from mediadedup.windows_release import ASSET_NAME, SOURCE_VERSION

ROOT = Path(__file__).resolve().parents[1]
APP = "MediaDedupClient"
EXE = f"{APP}.exe"


def write_archive(staging: Path, archive: Path, version: str) -> None:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Invalid client version: {version!r}")
    if not (staging / EXE).is_file() or not (staging / "_internal").is_dir():
        raise ValueError("Incomplete PyInstaller build")

    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(staging.rglob("*")):
            relative = path.relative_to(staging)
            if path.is_symlink() or not path.resolve().is_relative_to(staging.resolve()):
                raise ValueError(f"Unexpected link in build: {relative}")
            if path.is_dir():
                continue
            if (relative.as_posix() != EXE and relative.parts[0] != "_internal") or (
                path.name.lower() in {"client.toml", ".env", "client-version.txt"}
                or path.suffix.lower() in {".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3"}
            ):
                raise ValueError(f"Unexpected file in build: {relative}")
            bundle.write(path, f"{APP}/{relative.as_posix()}")
        bundle.writestr(f"{APP}/_internal/client-version.txt", version + "\n")


def main() -> None:
    if sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("Use 64-bit x86 Python for the Windows x64 release")
    version = os.environ.get("MEDIADEDUP_CLIENT_VERSION", SOURCE_VERSION)
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "build") as work:
        archive = Path(work) / ASSET_NAME
        write_archive(ROOT / "build" / "windows-staging" / APP, archive, version)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(work)
        executable = Path(work) / APP / EXE
        subprocess.run([str(executable), "--self-test", version], cwd=work, check=True, timeout=60)
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        archive.replace(output / ASSET_NAME)
        (output / f"{ASSET_NAME}.sha256").write_text(
            f"{digest}  {ASSET_NAME}\n", encoding="ascii", newline="\n"
        )
    print(f"Verified Windows x64 v{version}: {output / ASSET_NAME} ({digest})")


if __name__ == "__main__":
    main()
