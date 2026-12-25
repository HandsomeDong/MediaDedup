from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from mediadedup.api.schemas import UploadCheckRequest
from mediadedup.services.upload_checks import (IMAGE_TYPES, MAX_FILES, MAX_IMAGE_BYTES, MAX_VIDEO_BYTES,
                                              VIDEO_EXTENSIONS, UploadBatch, UploadChecks, UploadError)

logger = logging.getLogger(__name__)
_FREE_SPACE_RESERVE = 64 * 1024**2
_SPACE_CHECK_INTERVAL = 32 * 1024**2


@asynccontextmanager
async def upload_lifespan(app: FastAPI):
    checks = app.state.services.uploads

    async def expire_abandoned() -> None:
        while True:
            await asyncio.sleep(60)
            await run_in_threadpool(checks.maintain)

    await run_in_threadpool(checks.maintain, startup=True)
    cleaner = asyncio.create_task(expire_abandoned())
    try:
        yield
    finally:
        cleaner.cancel()
        with suppress(asyncio.CancelledError):
            await cleaner
        await run_in_threadpool(checks.maintain, shutdown=True)


async def _receive(request: Request, checks: UploadChecks, batch: UploadBatch, extension: str) -> dict[str, Any]:
    if extension not in IMAGE_TYPES | VIDEO_EXTENSIONS:
        raise UploadError(415, "不支持该媒体格式")
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/octet-stream":
        raise UploadError(415, "请上传二进制媒体文件")
    limit = MAX_IMAGE_BYTES if extension in IMAGE_TYPES else MAX_VIDEO_BYTES
    length = request.headers.get("content-length")
    if length is not None and (not length.isdecimal() or len(length) > 20):
        raise UploadError(400, "文件大小无效")
    expected = int(length) if length is not None else None
    if expected is not None and expected > limit:
        raise UploadError(413, "文件超过单个媒体的大小限制")
    if expected and shutil.disk_usage(checks.temp).free < expected + _FREE_SPACE_RESERVE:
        raise UploadError(507, "服务器临时空间不足")
    received = 0
    check_space_at = _SPACE_CHECK_INTERVAL if expected else 0
    digest = hashlib.sha256()
    with checks.temporary_file() as (path, stream):
        chunks = request.stream()
        while True:
            chunk = await asyncio.wait_for(anext(chunks, None), timeout=90)
            if not chunk:
                break
            batch.checkpoint()
            received += len(chunk)
            if received > limit:
                raise UploadError(413, "文件超过单个媒体的大小限制")
            # Chunked requests have no declared length. Recheck long uploads
            # too, since other clients may be using the same volume.
            if received >= check_space_at:
                if shutil.disk_usage(checks.temp).free < len(chunk) + _FREE_SPACE_RESERVE:
                    raise UploadError(507, "服务器临时空间不足")
                check_space_at = received + _SPACE_CHECK_INTERVAL
            digest.update(chunk)
            await run_in_threadpool(stream.write, chunk)
        stream.close()  # Release the Windows handle before invoking Pillow or FFmpeg.
        if not received or (expected is not None and expected != received):
            raise UploadError(422, "文件为空或传输不完整")
        result = await run_in_threadpool(batch.compare, checks.db, path, extension, digest.digest())
    # A successful response always follows deletion of the server copy.
    return {**result, "cleaned": True}


def register_upload_routes(app: FastAPI, checks: UploadChecks) -> None:
    @app.exception_handler(UploadError)
    async def upload_error(_request: Request, exc: UploadError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/api/v1/upload-checks/options")
    def upload_options() -> dict[str, Any]:
        return {"image_extensions": sorted(IMAGE_TYPES), "video_extensions": sorted(VIDEO_EXTENSIONS),
                "max_files": MAX_FILES, "max_image_bytes": MAX_IMAGE_BYTES, "max_video_bytes": MAX_VIDEO_BYTES}

    @app.post("/api/v1/upload-checks", status_code=201)
    def create_upload_check(body: UploadCheckRequest) -> dict[str, str]:
        token = checks.start(body.project_id, body.compare_within, body.file_count)
        return {"id": token}

    @app.post("/api/v1/upload-checks/{token}/files/{position}", openapi_extra={
        "requestBody": {"required": True, "content": {"application/octet-stream": {
            "schema": {"type": "string", "format": "binary"}}}}})
    async def check_file(request: Request, token: str, position: int,
                         extension: str = Query(min_length=2, max_length=10)) -> dict[str, Any]:
        """Send one file at a time with a zero-based position and its extension (e.g. .jpg)."""
        with checks.claim(token, position) as batch:
            try:
                return await _receive(request, checks, batch, extension.casefold())
            except asyncio.CancelledError:
                batch.cancelled.set()
                raise
            except (ClientDisconnect, TimeoutError):
                batch.cancelled.set()
                raise UploadError(408, "上传已中断，请重新开始")
            except UploadError as exc:
                if exc.status >= 500:
                    batch.cancelled.set()
                raise
            except OSError as exc:
                batch.cancelled.set()
                raise UploadError(507, "服务器无法保存临时文件，请检查磁盘空间和权限") from exc
            except Exception as exc:
                batch.cancelled.set()
                logger.exception("Upload check failed")
                raise UploadError(500, "查重失败，请检查服务器日志") from exc

    @app.delete("/api/v1/upload-checks/{token}", status_code=204)
    def cancel_upload_check(token: str) -> None:
        checks.cancel(token)
