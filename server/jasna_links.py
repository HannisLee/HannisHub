"""Jasna 单文件长期下载票据，供不能携带 Hub 会话的下载器使用。"""

import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from core import auth, database
from server import file_manager, jasna_client, jasna_manager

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
    lan: bool = False


_PRIVATE = tuple(ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _private_ipv4(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return any(address in network for network in _PRIVATE)


def _lan_origin(request: Request) -> str:
    # UDP connect 只查询系统默认出口，不发送报文，也不采用浏览器传入的 Host。
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            host = sock.getsockname()[0]
    except OSError:
        host = ""
    server = request.scope.get("server")
    if not server or not server[1] or not _private_ipv4(host):
        raise HTTPException(503, "未找到服务器内网地址，请使用普通下载")
    return f"http://{host}:{server[1]}"


def _direct_lan_request(request: Request) -> bool:
    # 要求下载器从私网直接访问 Hub 的私网地址，拒绝经公网域名或回环代理转发。
    server = request.scope.get("server")
    return bool(server and _private_ipv4(server[0]) and request.url.hostname == server[0]
                and request.client and _private_ipv4(request.client.host))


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


class UploadItem(BaseModel):
    name: str = Field(min_length=1, max_length=4096)
    size: int = Field(ge=0)


class CheckUploads(BaseModel):
    files: list[UploadItem] = Field(min_length=1, max_length=5000)


@router.post("/uploads/check")
def check_uploads(payload: CheckUploads, request: Request):
    """上传前去重：返回每个文件是否已完整保存在服务器。"""
    if not auth.is_terminal_admin(auth.current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return {"duplicates": file_manager.find_jasna_duplicates([(f.name, f.size) for f in payload.files])}


class DeleteFiles(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=200)


@router.post("/files/delete")
def delete_files(payload: DeleteFiles, request: Request):
    """永久删除文件列表中的原片或成片；先校验整批，处理中或排队中的文件一律拒绝。"""
    owner = auth.current_username(request.session)
    if not auth.is_terminal_admin(owner):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    files = []
    for raw in payload.paths:
        path = _library_file(raw)
        if path is None:
            raise HTTPException(400, "只能删除 ~/jasna/file/ 中的普通文件")
        if path.exists() and not path.is_file():
            raise HTTPException(400, "只能删除普通文件")
        files.append(path)
    busy = [t[key] for t in jasna_client.task_request("list", owner)["tasks"] if t["status"] == "running"
            for key in ("input", "output") if t.get(key)]
    with database.transaction() as conn:
        busy.extend(row["input"] for row in conn.execute("SELECT input FROM jasna_queue WHERE error IS NULL"))
        # 任务也可能以整个目录为输入或输出
        if any(path == Path(item) or path.is_relative_to(item) for path in files for item in busy):
            raise HTTPException(409, "文件正在修复或排队，请先停止或移出队列")
        for path in files:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise HTTPException(500, f"删除 {path.name} 失败：{exc.strerror}") from exc
    for folder in {path.parent for path in files} - {file_manager.JASNA_UPLOAD_ROOT.expanduser()}:
        try:
            folder.rmdir()  # 仅清理已空的上传编号目录
        except OSError:
            pass
    return {"deleted": len(files)}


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
    origin = _lan_origin(request) if target.lan else None
    # 前缀也参与摘要，移除前缀不能将内网票据改成普通票据。
    ticket = ("lan." if target.lan else "") + secrets.token_urlsafe(32)
    with database.transaction() as conn:
        conn.execute("DELETE FROM jasna_links WHERE expires <= ?", (now,))
        conn.execute(
            "INSERT INTO jasna_links(digest,owner,task_id,path,signature,expires) VALUES(?,?,?,?,?,?)",
            (_digest(ticket), owner, target.task_id, str(path), json.dumps(signature), PERMANENT),
        )
    # 有些下载器只读取地址末段，保留实际文件名并对单个路径段编码。
    result = {"path": DIRECT + ticket + "/" + quote(path.name, safe=""), "expires_at": None}
    if origin:
        result["lan_origin"] = origin
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/copies")
def copy_counts(request: Request):
    """按文件返回直链复制次数；每次复制签发一条票据，文件被替换后重新计数。"""
    owner = auth.current_username(request.session)
    if not auth.is_terminal_admin(owner):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    with database.connect() as conn:
        rows = conn.execute("SELECT path,signature,COUNT(*) AS n FROM jasna_links WHERE owner=? "
                            "GROUP BY path,signature", (owner,)).fetchall()
    return {"copies": {row["path"]: row["n"] for row in rows
                       if tuple(json.loads(row["signature"])) == jasna_manager._output_signature(Path(row["path"]))}}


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
def direct_download(ticket: str, filename: str, request: Request):
    missing = HTTPException(404, "下载链接无效或文件已变更", headers={"Cache-Control": "no-store"})
    if ticket.startswith("lan.") and not _direct_lan_request(request):
        raise missing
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
