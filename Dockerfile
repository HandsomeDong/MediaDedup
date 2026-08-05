# syntax=docker/dockerfile:1.7
FROM python:3.11-slim-bookworm

RUN sed -i 's/deb.debian.org/mirrors.aliyun.com/g' /etc/apt/sources.list.d/debian.sources


LABEL org.opencontainers.image.title="MediaDedup" \
      org.opencontainers.image.description="Local-first media duplicate detection server"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MEDIADEDUP_DATA_DIR=/var/lib/mediadedup \
    MEDIADEDUP_BOOTSTRAP_FILE=/var/lib/mediadedup/bootstrap.toml

RUN apt-get update \
    && apt-get install --no-install-recommends -y ffmpeg libglib2.0-0 libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/mediadedup
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir .

RUN mkdir -p /var/lib/mediadedup \
    && chown -R 1028:100 /var/lib/mediadedup

VOLUME ["/var/lib/mediadedup"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=15s --start-period=60s --retries=5 \
  CMD python -c "import json,urllib.request; r=json.load(urllib.request.urlopen('http://127.0.0.1:8765/api/v1/health/live', timeout=10)); assert r['status'] == 'ok'" || exit 1

# MediaDedup must remain a single process: task control and the SQLite writer are
# intentionally not shared between multiple Uvicorn workers.

CMD ["mediadedup-server", "--host", "0.0.0.0", "--port", "8765"]
