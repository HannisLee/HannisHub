"""HTML 中转：外部 Agent 用专用密钥上传单个 HTML 文件，Hub 返回可公网访问的链接。

- 上传：`POST /api/html-relay/publish`，`Authorization: Bearer hrelay_...`，请求体即 HTML 原文；
  带 `?id=` 时覆盖已有页面（链接不变）。不走浏览器会话，由本模块自行校验密钥。
- 访问：`GET /p/{id}` 匿名可读。响应带 CSP `sandbox`（不含 allow-same-origin），
  页面脚本运行在不透明源中，无法读取 Hub 的 Cookie 或调用同源 API。
- 管理：`/api/html-relay`（管理员与已授权终端账号）查看密钥、Skill 所需信息与已发布页面，可轮换密钥、删除页面。
"""

from __future__ import annotations

import hmac
import html
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from core import auth, database
from core.auth import ADMIN_USERNAME, current_username, get_settings_section, is_terminal_admin, update_settings_section

SETTINGS_SECTION = "html_relay"
PUBLISH_PATH = "/api/html-relay/publish"
PAGE_PREFIX = "/p/"
MAX_HTML_BYTES = 20 * 1024 * 1024
TOKEN_PREFIX = "hrelay_"
PAGE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
# 允许脚本、表单提交、弹窗与下载，但不给同源权限：页面与 Hub 会话完全隔离
PAGE_CSP = "sandbox allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-modals allow-downloads"

router = APIRouter()


# ---------- 配置与密钥 ----------

def _config() -> dict[str, Any]:
    data = get_settings_section(SETTINGS_SECTION)
    return data if isinstance(data, dict) else {}


def _ensure_key() -> dict[str, Any]:
    """首次读取时生成密钥并写回配置。"""
    cfg = _config()
    if not str(cfg.get("api_key") or "").startswith(TOKEN_PREFIX):
        cfg["api_key"] = TOKEN_PREFIX + secrets.token_urlsafe(32)
        update_settings_section(SETTINGS_SECTION, cfg)
    return cfg


def rotate_key() -> dict[str, Any]:
    cfg = _config()
    cfg["api_key"] = TOKEN_PREFIX + secrets.token_urlsafe(32)
    update_settings_section(SETTINGS_SECTION, cfg)
    return cfg


def set_public_base_url(value: str) -> dict[str, Any]:
    value = value.strip().rstrip("/")
    if value and not re.match(r"^https?://[^\s/]+$", value):
        raise HTTPException(status_code=400, detail="公网地址需形如 https://example.com，不带路径")
    cfg = _config()
    cfg["public_base_url"] = value
    update_settings_section(SETTINGS_SECTION, cfg)
    return cfg


def token_owner(token: str) -> str | None:
    if not token.isascii() or not token.startswith(TOKEN_PREFIX):
        return None
    if hmac.compare_digest(token, str(_config().get("api_key") or "")):
        return ADMIN_USERNAME
    for owner, key in auth.terminal_relay_keys().items():
        if hmac.compare_digest(token, key):
            return owner
    return None


def verify_token(token: str) -> bool:
    return token_owner(token) is not None


def bearer_token(scope: dict[str, Any]) -> str:
    """从 Authorization: Bearer 或 X-Html-Relay-Key 取出密钥。"""
    headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
    auth = headers.get(b"authorization", b"").decode("latin-1", errors="ignore").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return headers.get(b"x-html-relay-key", b"").decode("latin-1", errors="ignore").strip()


def _base_url(request: Request) -> str:
    configured = str(_config().get("public_base_url") or "").strip().rstrip("/")
    return configured or str(request.base_url).rstrip("/")


# ---------- 存储 ----------

def _extract_title(content: bytes, fallback: str) -> str:
    match = TITLE_RE.search(content[:65536])
    raw = match.group(1).decode("utf-8", errors="ignore") if match else ""
    title = " ".join(html.unescape(raw).split())[:200]
    return title or fallback


def save_page(content: bytes, page_id: str | None, title: str | None, filename: str | None, owner: str) -> dict[str, Any]:
    if not content.strip():
        raise HTTPException(status_code=400, detail="HTML 内容为空")
    if len(content) > MAX_HTML_BYTES:
        raise HTTPException(status_code=413, detail=f"HTML 超过 {MAX_HTML_BYTES // 1024 // 1024} MB 上限")
    now = time.time()
    final_title = (title or "").strip()[:200] or _extract_title(content, (filename or "").strip()[:200] or "未命名页面")
    with database.transaction() as conn:
        if page_id:
            if not PAGE_ID_RE.match(page_id):
                raise HTTPException(status_code=400, detail="页面 id 格式无效")
            cur = conn.execute(
                "UPDATE html_relay_pages SET content = ?, title = ?, size = ?, updated = ? WHERE owner = ? AND id = ?",
                (content, final_title, len(content), now, owner, page_id),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="要覆盖的页面不存在")
        else:
            page_id = secrets.token_urlsafe(9)
            conn.execute(
                "INSERT INTO html_relay_pages (owner, id, title, content, size, created, updated) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (owner, page_id, final_title, content, len(content), now, now),
            )
    return {"id": page_id, "title": final_title, "size": len(content), "updated": now}


def load_page(page_id: str) -> bytes | None:
    if not PAGE_ID_RE.match(page_id):
        return None
    with database.connect() as conn:
        row = conn.execute("SELECT content FROM html_relay_pages WHERE id = ?", (page_id,)).fetchone()
    return bytes(row["content"]) if row else None


def list_pages(owner: str) -> list[dict[str, Any]]:
    with database.connect() as conn:
        rows = conn.execute(
            "SELECT id, title, size, created, updated FROM html_relay_pages WHERE owner = ? ORDER BY updated DESC LIMIT 500",
            (owner,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_page(owner: str, page_id: str) -> bool:
    with database.connect() as conn:
        cur = conn.execute("DELETE FROM html_relay_pages WHERE owner = ? AND id = ?", (owner, page_id))
    return cur.rowcount > 0


# ---------- 路由 ----------

def _require_admin(request: Request) -> str:
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(status_code=403, detail="仅管理员可管理 HTML 中转")
    return str(username)


def _require_owner(request: Request) -> str:
    username = current_username(request.session)
    if username and "html_relay" in auth.terminal_permissions(username):
        return username
    return _require_admin(request)


def _snapshot(request: Request) -> dict[str, Any]:
    owner = _require_owner(request)
    cfg = _ensure_key() if owner == ADMIN_USERNAME else _config()
    base = _base_url(request)
    pages = list_pages(owner)
    for page in pages:
        page["url"] = f"{base}{PAGE_PREFIX}{page['id']}"
    return {
        "api_key": cfg["api_key"] if owner == ADMIN_USERNAME else auth.terminal_relay_key(owner),
        "public_base_url": str(cfg.get("public_base_url") or ""),
        "effective_base_url": base,
        "publish_url": f"{base}{PUBLISH_PATH}",
        "max_bytes": MAX_HTML_BYTES,
        "pages": pages,
    }


@router.get("/api/html-relay")
async def html_relay_status(request: Request):
    return JSONResponse(await run_in_threadpool(_snapshot, request))


@router.put("/api/html-relay/settings")
async def html_relay_settings(request: Request):
    _require_admin(request)
    payload = await request.json()
    await run_in_threadpool(set_public_base_url, str((payload or {}).get("public_base_url") or ""))
    return JSONResponse(await run_in_threadpool(_snapshot, request))


@router.post("/api/html-relay/rotate-key")
async def html_relay_rotate(request: Request):
    owner = _require_owner(request)
    if owner == ADMIN_USERNAME:
        await run_in_threadpool(rotate_key)
    else:
        await run_in_threadpool(auth.terminal_relay_key, owner, True)
    return JSONResponse(await run_in_threadpool(_snapshot, request))


@router.delete("/api/html-relay/pages/{page_id}")
async def html_relay_delete(page_id: str, request: Request):
    owner = _require_owner(request)
    if not await run_in_threadpool(delete_page, owner, page_id):
        raise HTTPException(status_code=404, detail="页面不存在")
    return JSONResponse({"ok": True})


@router.post(PUBLISH_PATH)
async def html_relay_publish(request: Request):
    """Agent 上传入口：请求体为 HTML 原文（也接受 multipart 的 file 字段）；中间件已校验密钥。"""
    owner = token_owner(bearer_token(request.scope))
    if not owner:
        raise HTTPException(status_code=401, detail="HTML 中转密钥无效")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_HTML_BYTES + 1024 * 1024:
        raise HTTPException(status_code=413, detail="HTML 超过大小上限")
    filename = request.query_params.get("filename")
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="multipart 需要 file 字段")
        content = await upload.read()
        filename = filename or getattr(upload, "filename", None)
    else:
        content = await request.body()
    page = await run_in_threadpool(
        save_page, content, request.query_params.get("id"), request.query_params.get("title"), filename, owner,
    )
    page["url"] = f"{_base_url(request)}{PAGE_PREFIX}{page['id']}"
    return JSONResponse(page)


@router.get(PAGE_PREFIX + "{page_id}")
async def html_relay_page(page_id: str):
    """公开访问页面：沙箱 CSP 隔离脚本，禁止被嗅探为其他类型。"""
    content = await run_in_threadpool(load_page, page_id)
    if content is None:
        return HTMLResponse("<!doctype html><meta charset=utf-8><title>404</title><p>页面不存在或已删除</p>", status_code=404)
    return HTMLResponse(content, headers={
        "Content-Security-Policy": PAGE_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-cache",
        "X-Robots-Tag": "noindex, nofollow",
    })
