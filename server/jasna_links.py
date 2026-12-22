"""Jasna 单文件长期下载票据，供不能携带 Hub 会话的下载器使用。"""

import hashlib
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from core import auth, database
from server import file_manager, jasna_manager

router = APIRouter(prefix="/api/jasna")
PERMANENT = (1 << 63) - 1  # 与 v18 迁移使用相同的永久标记
DIRECT = "/api/jasna/direct/"


class _HideTicket(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn 的第三个访问日志参数包含完整请求路径和查询串。
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and str(args[2]).startswith(DIRECT):
            record.args = (*args[:2], DIRECT + "[已隐藏]", *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_HideTicket())


class LinkTarget(BaseModel):
    task_id: str | None = None
    path: str | None = None


def _library_file(raw: str) -> Path | None:
    """仅接受列表可见的文件，拒绝目录逃逸、链接、上传分片和修复临时文件。"""
    root = file_manager.JASNA_UPLOAD_ROOT.expanduser()
    path = Path(raw)
    if "\x00" in raw or not path.is_relative_to(root):
        return None
    parts = path.relative_to(root).parts
    if len(parts) != 1 and not (len(parts) == 2 and re.fullmatch(r"[a-f0-9]{32}", parts[0])):
        return None
    if path.name in {"..", ".upload"} or re.fullmatch(r"(input|output)_[a-f0-9]{12}\.[^.]+", path.name, re.I):
        return None
    if path.parent.is_symlink() or path.is_symlink() or root.is_symlink():
        return None
    return path


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode()).hexdigest()


def _legacy_filename(path: Path) -> str:
    # 兼容旧版已签发的直链，允许下载器继续用原地址分段请求。
    ext = path.suffix if re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", path.suffix) else ".bin"
    return "jasna" + ext.lower()


@router.post("/download-links")
def issue_link(target: LinkTarget, request: Request):
    owner = auth.current_username(request.session)
    if not auth.is_terminal_admin(owner):
        raise HTTPException(403, "仅管理员可生成下载链接")
    if bool(target.task_id) == bool(target.path):
        raise HTTPException(400, "请指定单个文件或修复任务")
    path = (jasna_manager.download_path(target.task_id, owner)
            if target.task_id else _library_file(target.path))
    signature = jasna_manager._output_signature(path)
    if not path or not signature:
        raise HTTPException(404, "文件不存在或不可下载")
    now = int(time.time())
    ticket = secrets.token_urlsafe(32)
    with database.transaction() as conn:
        conn.execute("DELETE FROM jasna_links WHERE expires <= ?", (now,))
        conn.execute(
            "INSERT INTO jasna_links(digest,owner,task_id,path,signature,expires) VALUES(?,?,?,?,?,?)",
            (_digest(ticket), owner, target.task_id, str(path), json.dumps(signature), PERMANENT),
        )
    # 有些下载器只读取地址末段，保留实际文件名并对单个路径段编码。
    return JSONResponse({"path": DIRECT + ticket + "/" + quote(path.name, safe=""), "expires_at": None},
                        headers={"Cache-Control": "no-store"})


class _PinnedFile(FileResponse):
    """固定本次请求已校验的文件描述符，避免重新按路径打开时发生替换。"""

    def __init__(self, path: Path, signature: tuple):
        self.fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(self.fd)
            if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) != signature:
                raise FileNotFoundError
            super().__init__(
                f"/proc/self/fd/{self.fd}", filename=path.name, stat_result=info,
                media_type="application/octet-stream",
                headers={"Cache-Control": "private, no-store, no-transform", "Referrer-Policy": "no-referrer",
                         "X-Content-Type-Options": "nosniff", "Accept-Ranges": "bytes"},
            )
        except Exception:
            os.close(self.fd)
            raise

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            os.close(self.fd)


@router.api_route("/direct/{ticket}/{filename}", methods=["GET", "HEAD"])
def direct_download(ticket: str, filename: str):
    missing = HTTPException(404, "下载链接无效或文件已变更", headers={"Cache-Control": "no-store"})
    with database.connect() as conn:
        row = conn.execute(
            "SELECT owner,task_id,path,signature FROM jasna_links WHERE digest=? AND expires>?",
            (_digest(ticket), time.time()),
        ).fetchone()
    if not row or not auth.is_terminal_admin(row["owner"]):
        raise missing
    path = (jasna_manager.download_path(row["task_id"], row["owner"])
            if row["task_id"] else _library_file(row["path"]))
    if not path or str(path) != row["path"] or filename not in (path.name, _legacy_filename(path)):
        raise missing
    try:
        return _PinnedFile(path, tuple(json.loads(row["signature"])))
    except OSError:
        raise missing from None
