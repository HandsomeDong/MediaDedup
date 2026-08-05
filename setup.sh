#!/bin/sh
set -eu

PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$PROJECT_DIR"

if [ -n "${MEDIADEDUP_PYTHON:-}" ]; then
    PYTHON=$MEDIADEDUP_PYTHON
elif command -v python3 >/dev/null 2>&1; then
    PYTHON=$(command -v python3)
elif command -v python >/dev/null 2>&1; then
    PYTHON=$(command -v python)
else
    echo "MediaDedup requires Python 3.11 or newer." >&2
    exit 1
fi

"$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' || {
    echo "The selected Python is older than 3.11: $PYTHON" >&2
    exit 1
}

if [ ! -x "$PROJECT_DIR/.venv/bin/python" ]; then
    echo "Creating virtual environment: $PROJECT_DIR/.venv"
    "$PYTHON" -m venv "$PROJECT_DIR/.venv"
fi

VENV_PYTHON="$PROJECT_DIR/.venv/bin/python"
"$VENV_PYTHON" -m pip install --upgrade pip
"$VENV_PYTHON" -m pip install -e "$PROJECT_DIR"

if ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    echo "WARNING: ffmpeg/ffprobe were not found in PATH. Install FFmpeg before scanning videos." >&2
fi

echo "MediaDedup is installed. Start it with:"
echo "  ./run_server.sh"

