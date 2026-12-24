"""抖音视频下载：粘贴分享链接，后台保存最高清晰度的无水印视频，再交给浏览器下载。"""

import logging
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

from core import auth, database
from tools.douyin.download import download_video, parse_share_text

LOGGER = logging.getLogger("hannishub.douyin")
router = APIRouter(prefix="/api/douyin/downloads")

MAX_BYTES = 2 * 1024 ** 3
DOWNLOAD_TIMEOUT = 1800
KEEP_SECONDS = 24 * 3600
_FILE_NAME = re.compile(r"[0-9a-f]{32}\.(?:mp4|tmp)")

# 任务只存在内存中：文件仅供取回，Hub 重启后重新粘贴链接即可
_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="douyin")


def _root() -> Path:
    return database.db_path().parent / "douyin_downloads"


def _owner(request: Request) -> str:
    username = auth.current_username(request.session)
    if not auth.is_terminal_admin(username):
        raise HTTPException(403, "抖音下载仅对管理员开放")
    return str(username)


def _file_name(title: str) -> str:
    """取话题标签之前的标题作为文件名，去掉各系统不允许的字符。"""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title.split("#")[0])
    return (" ".join(name.split())[:60].strip(" .") or "抖音视频") + ".mp4"


def _cleanup() -> None:
    """清除超过保留时间的任务和文件，包括上次运行遗留的文件。"""
    deadline = time.time() - KEEP_SECONDS
    with _lock:
        for job_id in [key for key, job in _jobs.items()
                       if job["status"] in {"completed", "error"} and job["created_at"] < deadline]:
            del _jobs[job_id]
    for path in _root().glob("*"):
        try:
            if _FILE_NAME.fullmatch(path.name) and path.stat().st_mtime < deadline:
                path.unlink()
        except FileNotFoundError:
            continue


def _run(job_id: str) -> None:
    job = _jobs[job_id]
    temporary = _root() / f"{job_id}.tmp"
    try:
        job["status"] = "downloading"
        if shutil.disk_usage(_root()).free < MAX_BYTES * 2:
            raise RuntimeError("服务器磁盘空间不足")
        media = download_video(job["source_url"], temporary, MAX_BYTES, full_video=True, timeout=DOWNLOAD_TIMEOUT)
        size = temporary.stat().st_size
        temporary.replace(_root() / f"{job_id}.mp4")
        job.update(title=media["title"], source_url=media["source_url"], filename=_file_name(media["title"]),
                   size=size, status="completed")
    except (RuntimeError, ValueError) as exc:
        job.update(status="error", error=str(exc))
    except Exception:
        LOGGER.exception("抖音视频下载失败")
        job.update(status="error", error="下载失败，请稍后重试")
    finally:
        temporary.unlink(missing_ok=True)


def _public(job: dict[str, Any]) -> dict[str, Any]:
    result = {key: value for key, value in job.items() if key != "owner"}
    if job["status"] == "downloading":
        try:
            result["size"] = (_root() / f"{job['id']}.tmp").stat().st_size
        except FileNotFoundError:
            pass
    return result


@router.get("")
def list_downloads(request: Request):
    owner = _owner(request)
    with _lock:
        jobs = [job for job in _jobs.values() if job["owner"] == owner]
    return {"downloads": [_public(job) for job in reversed(jobs)]}


@router.post("", status_code=202)
def create_download(request: Request, payload: dict[str, Any] = Body(...)):
    owner = _owner(request)
    text = payload.get("text")
    if not isinstance(text, str) or len(text) > 4096:
        raise HTTPException(400, "请输入不超过 4096 字的抖音分享文案")
    try:
        source_url, _ = parse_share_text(text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _root().mkdir(parents=True, exist_ok=True)
    _cleanup()
    job = {"id": uuid.uuid4().hex, "owner": owner, "source_url": source_url, "title": "", "filename": "",
           "size": 0, "status": "queued", "error": "", "created_at": time.time()}
    with _lock:
        _jobs[job["id"]] = job
    _executor.submit(_run, job["id"])
    return {"download": _public(job)}


@router.api_route("/{job_id}/file", methods=["GET", "HEAD"])
def download_file(job_id: str, request: Request):
    owner = _owner(request)
    job = _jobs.get(job_id)
    path = _root() / f"{job_id}.mp4"
    if not job or job["owner"] != owner or job["status"] != "completed" or not path.is_file():
        raise HTTPException(404, "文件不存在或已过期，请重新粘贴链接下载")
    return FileResponse(path, filename=job["filename"], media_type="application/octet-stream",
                        headers={"Cache-Control": "private, no-cache, no-transform"})
