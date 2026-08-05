#!/bin/sh
set -eu
set -f

PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$PROJECT_DIR"

if [ -n "${MEDIADEDUP_PYTHON:-}" ]; then
    PYTHON=$MEDIADEDUP_PYTHON
elif [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
    PYTHON="$PROJECT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON=$(command -v python3)
elif command -v python >/dev/null 2>&1; then
    PYTHON=$(command -v python)
else
    echo "MediaDedup requires Python 3.11 or newer. Run ./setup.sh first." >&2
    exit 1
fi

"$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' || {
    echo "The selected Python is older than 3.11: $PYTHON" >&2
    exit 1
}

export PYTHONPATH="$PROJECT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
HOST=${MEDIADEDUP_HOST:-127.0.0.1}
PORT=${MEDIADEDUP_PORT:-8765}
BOOTSTRAP=${MEDIADEDUP_BOOTSTRAP_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/MediaDedup Server/bootstrap.toml}
DATA_ROOT=${MEDIADEDUP_DATA_DIR:-}
MEDIA_ROOTS=${MEDIADEDUP_MEDIA_ROOTS:-}
INCREMENTAL_ROOTS=${MEDIADEDUP_INCREMENTAL_ROOTS:-}

if [ ! -f "$BOOTSTRAP" ]; then
    if [ -z "$DATA_ROOT" ]; then
        if [ -t 0 ]; then
            DEFAULT_DATA=${XDG_DATA_HOME:-$HOME/.local/share}/mediadedup
            printf 'Application data directory [%s]: ' "$DEFAULT_DATA"
            IFS= read -r DATA_ROOT
            DATA_ROOT=${DATA_ROOT:-$DEFAULT_DATA}
        else
            echo "First start requires MEDIADEDUP_DATA_DIR or --data-root." >&2
            exit 1
        fi
    fi
    if [ -z "$MEDIA_ROOTS" ]; then
        if [ -t 0 ]; then
            printf 'Media root directory (backend absolute path): '
            IFS= read -r MEDIA_ROOTS
        else
            echo "First start requires MEDIADEDUP_MEDIA_ROOTS or --media-root." >&2
            exit 1
        fi
    fi
    if [ -z "$MEDIA_ROOTS" ]; then
        echo "At least one media root directory is required on first start." >&2
        exit 1
    fi
fi

if [ -n "$DATA_ROOT" ]; then
    case $DATA_ROOT in /*) ;; *) echo "Data directory must be an absolute path: $DATA_ROOT" >&2; exit 1 ;; esac
    mkdir -p "$DATA_ROOT"
fi

set -- --host "$HOST" --port "$PORT" "$@"
if [ -n "$DATA_ROOT" ]; then set -- --data-root "$DATA_ROOT" "$@"; fi
if [ -n "$MEDIA_ROOTS" ]; then
    OLD_IFS=$IFS
    IFS='|'
    for MEDIA_ROOT in $MEDIA_ROOTS; do
        case $MEDIA_ROOT in /*) ;; *) echo "Media directory must be an absolute path: $MEDIA_ROOT" >&2; exit 1 ;; esac
        if [ ! -d "$MEDIA_ROOT" ]; then
            echo "Media directory does not exist or is not mounted: $MEDIA_ROOT" >&2
            exit 1
        fi
        set -- --media-root "$MEDIA_ROOT" "$@"
    done
    IFS=$OLD_IFS
fi
if [ -n "$INCREMENTAL_ROOTS" ]; then
    OLD_IFS=$IFS
    IFS='|'
    for INCREMENTAL_ROOT in $INCREMENTAL_ROOTS; do
        case $INCREMENTAL_ROOT in /*) ;; *) echo "Incremental directory must be an absolute path: $INCREMENTAL_ROOT" >&2; exit 1 ;; esac
        if [ ! -d "$INCREMENTAL_ROOT" ]; then
            echo "Incremental directory does not exist or is not mounted: $INCREMENTAL_ROOT" >&2
            exit 1
        fi
        set -- --incremental-root "$INCREMENTAL_ROOT" "$@"
    done
    IFS=$OLD_IFS
fi

echo "Starting MediaDedup at http://$HOST:$PORT"
exec "$PYTHON" -m mediadedup.api.server "$@"
