"""HannisHub：综合管理站入口与登录网关。"""

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote, urlencode

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool, StrictInt
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from core.auth import (
    AuthMiddleware,
    authenticate,
    change_password,
    clear_login_failures,
    configure_admin,
    create_user,
    current_username,
    delete_user,
    ensure_auth_settings,
    get_settings_section,
    is_configured,
    is_login_allowed,
    account_role,
    is_terminal_admin,
    list_users,
    set_terminal_linux_user,
    terminal_account,
    terminal_permissions,
    login_session,
    login_account_key,
    migrate_legacy_admin,
    record_login_failure,
    set_user_password,
    update_settings_section,
    validate_password,
    validate_username,
)
from core import http_proxy, llm_relay, network_recovery, relay_remote
from model_manager import ai_settings
from chatworld import private_chat, chat_room, feature_requests, lobby_desks, lobby_linkup, lobby_notes, lobby_presence, lobby_profile, todos
from model_manager import ocr_records
from server import claude_sessions, douyin_downloads, jasna_links, jasna_queue
from server.jasna_client import task_request as jasna_task_request
from server import desk_browser, grafana_proxy, jasna_manager, remote_browser, remote_desktop, t3code_proxy, terminal_commands, terminal_client, terminal_notify, user_files
from server import gaussian_viewer, html_relay
from core.compression import SelectiveGZipMiddleware
from core.frontend import FrontendCacheMiddleware, FrontendStaticFiles
import model_manager.app as model_manager_app
from server.file_manager import (
    add_favorite,
    configured_roots,
    date_search_folders,
    delete_favorite,
    list_directory,
    list_markdown_files,
    list_favorites,
    list_ply_files,
    rename_favorite,
    resolve_file,
    download_response,
    read_markdown_file,
    save_roots,
    save_date_search_folders,
    search_ply_by_date,
    search_ply_by_range,
    pull_project_updates,
    upload_file as upload_file_to_directory,
    init_chunked_upload,
    init_jasna_upload,
    upload_chunk,
    complete_chunked_upload,
    abort_chunked_upload,
    sync_roots,
)
from server.point_cloud import resolve_cloud_file
from server import remote_files
import prompt_service.app as prompt_service_app
import prompt_service.lobby as prompt_lobby
import server.app as server_manager_app

USERNAME_LIMIT = 64
ROOT_DIR = Path(__file__).resolve().parent
FRONTEND_OUT_DIR = ROOT_DIR / "frontend" / "out"
# 提示词语音输入与模型管理运行在同一 Hub 进程中，优先复用受管本机 ASR。
prompt_service_app.audio_service.configure_local_asr(
    model_manager_app.get_running_asr_service,
    model_manager_app.transcribe_with_managed_asr,
    model_manager_app.transcribe_realtime_with_managed_asr,
)
# 中转站 ASR 转发优先复用受管本机 ASR，留空自定义地址即可自动跟随运行中的本机 ASR。
llm_relay.relay_service.configure_local_asr(
    model_manager_app.get_running_asr_service,
    model_manager_app._qwen3_asr_model_from_command,
)
# 中转站提示词同步与本机提示词共用同一存储与互斥锁。
llm_relay.relay_service.configure_prompt_store(prompt_service_app)
# OCR 识别记录由 Hub 后台调用受管小米 OCR 服务。
ocr_records.configure(model_manager_app.get_running_ocr_service)
SERVICES: list[dict[str, str]] = [
    {
        "id": "llama-manager",
        "name": "模型管理",
        "description": "本机模型、GPU、受管进程与 ASR 服务管理",
        "path": "/llama-manager/",
        "icon": "🦙",
    },
    {
        "id": "server",
        "name": "Server",
        "description": "SSH 服务器连接、远端时间与定时任务管理",
        "path": "/server/",
        "icon": "🧭",
    },
    {
        "id": "ai-settings",
        "name": "AI 设置",
        "description": "集中配置 OpenAI 兼容接口与各模块的 AI 提示词",
        "path": "/settings/",
        "icon": "✦",
    },
    {
        "id": "prompt",
        "name": "在线提示词输入",
        "description": "大输入框快速编辑、复制并归档提示词",
        "path": "/prompt/",
        "icon": "✍️",
    },
    {
        "id": "file-manager",
        "name": "文件管理",
        "description": "浏览并下载本机家目录，同时提供点云预览",
        "path": "/files/",
        "icon": "🗂",
    },
]


@asynccontextmanager
async def lifespan(_: FastAPI):
    """由 Hub 统一管理子服务生命周期。"""
    await server_manager_app.start_scheduler()
    await prompt_service_app.audio_service.start()
    # 旧版 JSON 存储的 ASR / OCR 记录一次性迁入 SQLite（归属管理员），之后再恢复中断任务
    await run_in_threadpool(model_manager_app.migrate_legacy_asr_storage)
    await run_in_threadpool(ocr_records.migrate_legacy_storage)
    await model_manager_app.recover_interrupted_asr_tasks()
    ocr_records.recover_interrupted()
    auto_start_task = asyncio.create_task(model_manager_app.auto_start_watchdog())
    browser_reaper = asyncio.create_task(desk_browser.browsers.reap())
    relay_idle_watchdog = asyncio.create_task(relay_remote.idle_stop_watchdog())
    claude_sync = asyncio.create_task(claude_sessions.store.loop())
    await http_proxy.proxy_service.start_if_enabled()
    try:
        yield
    finally:
        await http_proxy.proxy_service.stop()
        await llm_relay.relay_service.close()
        remote_files.close_all()
        auto_start_task.cancel()
        browser_reaper.cancel()
        relay_idle_watchdog.cancel()
        claude_sync.cancel()
        with suppress(asyncio.CancelledError):
            await browser_reaper
        with suppress(asyncio.CancelledError):
            await relay_idle_watchdog
        await prompt_service_app.audio_service.stop()
        await server_manager_app.stop_scheduler()


LOGGER = logging.getLogger("hannishub")

app = FastAPI(title="HannisHub", lifespan=lifespan)
app.include_router(jasna_links.router)
app.include_router(douyin_downloads.router)
app.include_router(claude_sessions.router)

# 先添加 AuthMiddleware，再添加 SessionMiddleware，
# Starlette 会把最后添加的中间件放在最外层，因此 AuthMiddleware 可以读取已解析的会话。
app.add_middleware(AuthMiddleware)
_auth_settings = ensure_auth_settings().get("auth", {})
migrate_legacy_admin()
app.add_middleware(
    SessionMiddleware,
    secret_key=str(_auth_settings.get("session_secret")),
    session_cookie="hannishub_session",
    max_age=int(_auth_settings.get("session_max_age_seconds", 7 * 24 * 60 * 60)),
    same_site="strict",
    https_only=os.environ.get("HANNISHUB_HTTPS_ONLY", "").lower() in {"1", "true", "yes"},
)
# 最后添加的中间件位于最外层：压缩在认证之后作用于最终响应，覆盖所有挂载的子服务
app.add_middleware(SelectiveGZipMiddleware)
app.add_middleware(FrontendCacheMiddleware)

def _frontend_page(route: str) -> FileResponse | None:
    """返回静态导出的统一前端页面；尚未构建时交由旧页面兼容。"""
    page_path = FRONTEND_OUT_DIR / route.strip("/") / "index.html" if route.strip("/") else FRONTEND_OUT_DIR / "index.html"
    if page_path.is_file():
        return FileResponse(page_path)
    return None


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
async def index():
    """管理员首页默认进入终端，未构建时保留旧版入口。"""
    if (FRONTEND_OUT_DIR / "terminal" / "index.html").is_file():
        return RedirectResponse("/terminal", status_code=303, headers={"Cache-Control": "no-store"})
    return FileResponse(ROOT_DIR / "legacy" / "index.html")


@app.get("/login", include_in_schema=False)
async def login_page():
    """返回登录 / 首次初始化页面。"""
    return _frontend_page("login") or FileResponse(ROOT_DIR / "legacy" / "login.html")


async def _new_frontend_route(route: str) -> FileResponse:
    """返回已构建的 Next.js 页面，并给出可操作的未构建提示。"""
    page = _frontend_page(route)
    if page:
        return page
    raise HTTPException(status_code=503, detail="统一前端尚未构建，请在 frontend/ 中执行 npm run build 后重启服务")


@app.get("/llama/models", include_in_schema=False)
@app.get("/llama/models/", include_in_schema=False)
async def llama_models_page():
    return await _new_frontend_route("llama/models")


@app.get("/llama/processes", include_in_schema=False)
@app.get("/llama/processes/", include_in_schema=False)
async def llama_processes_page():
    return await _new_frontend_route("llama/processes")


@app.get("/llama/gpu", include_in_schema=False)
@app.get("/llama/gpu/", include_in_schema=False)
async def llama_gpu_page():
    return await _new_frontend_route("llama/gpu")


@app.get("/llama/asr", include_in_schema=False)
@app.get("/llama/asr/", include_in_schema=False)
async def llama_asr_page():
    return await _new_frontend_route("llama/asr")


@app.get("/llama/ocr", include_in_schema=False)
@app.get("/llama/ocr/", include_in_schema=False)
async def llama_ocr_page():
    return await _new_frontend_route("llama/ocr")


@app.get("/llama/settings", include_in_schema=False)
@app.get("/llama/settings/", include_in_schema=False)
async def llama_settings_page():
    return await _new_frontend_route("llama/settings")


@app.get("/server/connections", include_in_schema=False)
@app.get("/server/connections/", include_in_schema=False)
async def server_connections_page():
    return await _new_frontend_route("server/connections")


@app.get("/server/tasks", include_in_schema=False)
@app.get("/server/tasks/", include_in_schema=False)
async def server_tasks_page():
    return await _new_frontend_route("server/tasks")


@app.get("/prompts", include_in_schema=False)
@app.get("/prompts/", include_in_schema=False)
async def prompts_page():
    return await _new_frontend_route("prompts")


@app.get("/prompts/lobby", include_in_schema=False)
@app.get("/prompts/lobby/", include_in_schema=False)
async def prompts_lobby_page():
    return await _new_frontend_route("prompts/lobby")


@app.get("/settings", include_in_schema=False)
@app.get("/settings/", include_in_schema=False)
async def ai_settings_page():
    return await _new_frontend_route("settings")


@app.get("/settings/global", include_in_schema=False)
@app.get("/settings/global/", include_in_schema=False)
async def global_settings_page():
    return await _new_frontend_route("settings/global")


@app.get("/settings/proxy", include_in_schema=False)
@app.get("/settings/proxy/", include_in_schema=False)
async def proxy_settings_page():
    return await _new_frontend_route("settings/proxy")


@app.get("/settings/relay", include_in_schema=False)
@app.get("/settings/relay/", include_in_schema=False)
async def relay_settings_page():
    return await _new_frontend_route("settings/relay")


@app.get("/files", include_in_schema=False)
@app.get("/files/", include_in_schema=False)
async def files_page():
    return await _new_frontend_route("files")


@app.get("/files/documents", include_in_schema=False)
@app.get("/files/documents/", include_in_schema=False)
async def files_documents_page():
    return await _new_frontend_route("files/documents")


@app.get("/files/server", include_in_schema=False)
@app.get("/files/server/", include_in_schema=False)
async def files_server_page():
    return await _new_frontend_route("files/server")


@app.get("/files/point-clouds", include_in_schema=False)
@app.get("/files/point-clouds/", include_in_schema=False)
async def files_point_clouds_page():
    return await _new_frontend_route("files/point-clouds")


@app.get("/settings/users", include_in_schema=False)
@app.get("/settings/users/", include_in_schema=False)
async def users_page():
    return await _new_frontend_route("settings/users")


@app.get("/chat", include_in_schema=False)
@app.get("/chat/", include_in_schema=False)
async def chat_page():
    return await _new_frontend_route("chat")


@app.get("/chat-lobby", include_in_schema=False)
@app.get("/chat-lobby/", include_in_schema=False)
async def chat_lobby_page():
    return await _new_frontend_route("chat-lobby")


@app.get("/todo", include_in_schema=False)
@app.get("/todo/", include_in_schema=False)
async def todo_page():
    return await _new_frontend_route("todo")


@app.get("/todo/settings", include_in_schema=False)
@app.get("/todo/settings/", include_in_schema=False)
async def todo_settings_page():
    return await _new_frontend_route("todo/settings")


@app.get("/terminal", include_in_schema=False)
@app.get("/terminal/", include_in_schema=False)
async def terminal_page():
    return await _new_frontend_route("terminal")


@app.get("/browser", include_in_schema=False)
@app.get("/browser/", include_in_schema=False)
async def browser_page():
    return await _new_frontend_route("browser")


@app.api_route(remote_browser.PREFIX + "{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def browser_resource(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "远程浏览器仅对管理员开放")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    return await remote_browser.resource(request)


@app.websocket(remote_browser.PREFIX + "api/websockets")
async def browser_socket(websocket: WebSocket):
    if (not is_terminal_admin(current_username(websocket.session))
            or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket)):
        await websocket.close(code=4403)
        return
    await remote_browser.stream(websocket)


@app.get("/desktop", include_in_schema=False)
@app.get("/desktop/", include_in_schema=False)
async def desktop_page():
    return await _new_frontend_route("desktop")


@app.get(remote_desktop.PREFIX_NO_SLASH, include_in_schema=False)
async def desktop_session_redirect(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "远程桌面仅对管理员开放")
    return remote_desktop.redirect_to_slash(request)


@app.api_route(
    remote_desktop.PREFIX + "{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def desktop_resource(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "远程桌面仅对管理员开放")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    return await remote_desktop.resource(request)


@app.websocket(remote_desktop.PREFIX + "{path:path}")
async def desktop_socket(websocket: WebSocket):
    if (not is_terminal_admin(current_username(websocket.session))
            or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket)):
        await websocket.close(code=4403)
        return
    await remote_desktop.stream(websocket)


@app.get("/douyin", include_in_schema=False)
@app.get("/douyin/", include_in_schema=False)
async def douyin_page():
    return await _new_frontend_route("douyin")


@app.get("/jasna", include_in_schema=False)
@app.get("/jasna/", include_in_schema=False)
async def jasna_page():
    return await _new_frontend_route("jasna")


@app.get("/code", include_in_schema=False)
@app.get("/code/", include_in_schema=False)
async def code_page():
    return await _new_frontend_route("code")


@app.get("/claude", include_in_schema=False)
@app.get("/claude/", include_in_schema=False)
async def claude_page():
    return await _new_frontend_route("claude")


@app.get("/api/jasna/info")
async def jasna_info(request: Request, check_activation: bool = True):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await asyncio.to_thread(jasna_manager.get_info, check_activation)


@app.post("/api/jasna/activate")
async def jasna_activate(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    body = await request.json()
    code = str((body or {}).get("license_code") or "")
    online = bool((body or {}).get("online", False))
    try:
        return await asyncio.to_thread(jasna_manager.activate_license, code, online)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/jasna/profiles")
async def jasna_list_profiles(request: Request):
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return jasna_manager.list_profiles(username or "lihan")


@app.post("/api/jasna/profiles")
async def jasna_save_profile(request: Request):
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    body = await request.json()
    name = str((body or {}).get("name") or "")
    config = (body or {}).get("config")
    set_active = bool((body or {}).get("set_active", True))
    if not isinstance(config, dict):
        raise HTTPException(400, "config 必须是对象")
    try:
        return jasna_manager.save_profile(username or "lihan", name, config, set_active=set_active)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.put("/api/jasna/profiles/active")
async def jasna_set_active_profile(request: Request):
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    body = await request.json()
    name = str((body or {}).get("name") or "")
    return jasna_manager.set_active_profile(username or "lihan", name)


@app.delete("/api/jasna/profiles/{name}")
async def jasna_delete_profile(name: str, request: Request):
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    try:
        return jasna_manager.delete_profile(username or "lihan", name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/jasna/preview-command")
async def jasna_preview_command(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    body = await request.json()
    config = (body or {}).get("config") if isinstance(body, dict) and "config" in body else body
    if not isinstance(config, dict):
        raise HTTPException(400, "config 必须是对象")
    try:
        return jasna_manager.preview_command(config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/jasna/uploads")
async def jasna_upload_init(request: Request, payload: dict[str, Any] = Body(...)):
    """仅为 Jasna 本地文件开放 25 GB 分片会话，后续沿用文件管理接口。"""
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await run_in_threadpool(init_jasna_upload, payload, request)


@app.get("/api/jasna/tasks")
async def jasna_list_tasks(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await run_in_threadpool(jasna_queue.snapshot, current_username(request.session))


@app.post("/api/jasna/queue")
def jasna_enqueue(request: Request, payload: jasna_queue.Batch):
    owner = current_username(request.session)
    if not is_terminal_admin(owner):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return jasna_queue.enqueue(owner, payload)


@app.delete("/api/jasna/queue/{item_id}")
def jasna_dequeue(item_id: int, request: Request):
    owner = current_username(request.session)
    if not is_terminal_admin(owner):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return jasna_queue.remove(owner, item_id)


@app.put("/api/jasna/queue/{item_id}/position")
def jasna_move_queued(item_id: int, request: Request, payload: jasna_queue.Move):
    owner = current_username(request.session)
    if not is_terminal_admin(owner):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return jasna_queue.move(owner, item_id, payload)


@app.post("/api/jasna/tasks")
async def jasna_start_task(request: Request):
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    body = await request.json()
    config = (body or {}).get("config") if isinstance(body, dict) and "config" in body else body
    profile_name = str((body or {}).get("profile_name") or "") if isinstance(body, dict) else ""
    if not isinstance(config, dict):
        raise HTTPException(400, "config 必须是对象")
    if await run_in_threadpool(jasna_queue.has_pending, username):
        raise HTTPException(409, "已有排队任务，请使用加入队列")
    return await run_in_threadpool(jasna_task_request, "start", username, config=config, profile_name=profile_name)


@app.get("/api/jasna/tasks/{task_id}")
async def jasna_get_task(task_id: str, request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await run_in_threadpool(jasna_task_request, "get", current_username(request.session), task_id)


@app.api_route("/api/jasna/tasks/{task_id}/download", methods=["GET", "HEAD"])
async def jasna_download(task_id: str, request: Request):
    """仅允许任务创建者下载该任务实际生成的文件。"""
    username = current_username(request.session)
    if not is_terminal_admin(username):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    path = await run_in_threadpool(jasna_manager.download_path, task_id, username)
    if not path:
        raise HTTPException(404, "任务结果不存在、已被替换或尚未完成")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream",
                        headers={"Cache-Control": "private, no-cache, no-transform", "Accept-Ranges": "bytes"})


@app.post("/api/jasna/tasks/{task_id}/stop")
async def jasna_stop_task(task_id: str, request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await run_in_threadpool(jasna_task_request, "stop", current_username(request.session), task_id)


@app.delete("/api/jasna/tasks/{task_id}")
async def jasna_delete_task(task_id: str, request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "Jasna 仅对管理员开放")
    return await run_in_threadpool(jasna_task_request, "delete", current_username(request.session), task_id)


@app.get("/t3code", include_in_schema=False)
@app.get("/t3code/", include_in_schema=False)
async def t3code_page():
    return await _new_frontend_route("t3code")


@app.get("/api/t3code/targets")
async def t3code_targets(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "T3 Code 仅对管理员开放")
    return {"targets": t3code_proxy.list_targets()}


@app.get(t3code_proxy.PREFIX_NO_SLASH, include_in_schema=False)
async def t3code_proxy_root(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "T3 Code 仅对管理员开放")
    return RedirectResponse(url=t3code_proxy.PREFIX, status_code=307)


@app.api_route(
    t3code_proxy.PREFIX + "{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def t3code_resource(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "T3 Code 仅对管理员开放")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    return await t3code_proxy.resource(request)


@app.websocket(t3code_proxy.PREFIX + "{path:path}")
async def t3code_socket(websocket: WebSocket):
    if (not is_terminal_admin(current_username(websocket.session))
            or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket)):
        await websocket.close(code=4403)
        return
    await t3code_proxy.stream(websocket)


@app.get(t3code_proxy.REMOTE_PREFIX + "{target}", include_in_schema=False)
async def t3code_remote_root(target: str, request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "T3 Code 仅对管理员开放")
    resolved = t3code_proxy.resolve_remote_target(target)
    return RedirectResponse(url=resolved.prefix, status_code=307)


@app.api_route(
    t3code_proxy.REMOTE_PREFIX + "{target}/{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def t3code_remote_resource(target: str, request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(403, "T3 Code 仅对管理员开放")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    resolved = t3code_proxy.resolve_remote_target(target)
    return await t3code_proxy.resource(request, target=resolved)


@app.websocket(t3code_proxy.REMOTE_PREFIX + "{target}/{path:path}")
async def t3code_remote_socket(target: str, websocket: WebSocket):
    if (not is_terminal_admin(current_username(websocket.session))
            or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket)):
        await websocket.close(code=4403)
        return
    try:
        resolved = t3code_proxy.resolve_remote_target(target)
    except HTTPException:
        await websocket.close(code=4404)
        return
    await t3code_proxy.stream(websocket, target=resolved)


@app.get("/gpu-monitor", include_in_schema=False)
@app.get("/gpu-monitor/", include_in_schema=False)
async def gpu_monitor_page():
    return await _new_frontend_route("gpu-monitor")


def _can_view_gpu_monitor(username: str | None) -> bool:
    """集群 GPU 监控对管理员与终端账号开放；Grafana 代理不注入凭据，权限等同匿名查看。"""
    return account_role(username) in {"admin", "terminal"} if username else False


@app.get("/api/gpu-monitor/config")
async def gpu_monitor_config(request: Request):
    if not _can_view_gpu_monitor(current_username(request.session)):
        raise HTTPException(403, "集群 GPU 监控仅对管理员开放")
    return {
        "embed_url": grafana_proxy.get_embed_url(),
        "proxy_prefix": grafana_proxy.PREFIX,
    }


@app.get(grafana_proxy.PREFIX_NO_SLASH, include_in_schema=False)
async def gpu_monitor_proxy_root(request: Request):
    if not _can_view_gpu_monitor(current_username(request.session)):
        raise HTTPException(403, "集群 GPU 监控仅对管理员开放")
    return RedirectResponse(url=grafana_proxy.get_embed_url(), status_code=307)


@app.api_route(
    grafana_proxy.PREFIX + "{path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def gpu_monitor_resource(request: Request):
    username = current_username(request.session)
    if not _can_view_gpu_monitor(username):
        raise HTTPException(403, "集群 GPU 监控仅对管理员开放")
    # 终端账号只读：放行页面、资源与面板查询（Grafana 的 /api/ds/query 使用 POST）
    if not is_terminal_admin(username) and request.method not in {"GET", "HEAD", "POST", "OPTIONS"}:
        raise HTTPException(403, "集群 GPU 监控仅可查看")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    return await grafana_proxy.resource(request)


@app.websocket(grafana_proxy.PREFIX + "{path:path}")
async def gpu_monitor_socket(websocket: WebSocket):
    if (not _can_view_gpu_monitor(current_username(websocket.session))
            or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket)):
        await websocket.close(code=4403)
        return
    await grafana_proxy.stream(websocket)


@app.post("/api/chat-lobby/desk-browser/start")
async def start_desk_browser(request: Request):
    owner = _require_user(request)
    desk_browser.browsers.bind_session(request.session)
    if not desk_browser.browsers.session_allowed(request.session):
        raise HTTPException(403, "浏览器会话已退出，请重新登录")
    if not await run_in_threadpool(lobby_desks.owned_desk, owner):
        raise HTTPException(403, "请先认领自己的工位")
    profile = await desk_browser.browsers.start(owner)
    return {"url": f"{desk_browser.PREFIX}{profile}/"}


@app.api_route(desk_browser.PREFIX + "{profile}/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def desk_browser_resource(profile: str, path: str, request: Request):
    if (desk_browser.profile_id(_require_user(request)) != profile
            or not desk_browser.browsers.session_allowed(request.session)):
        raise HTTPException(404, "浏览器会话不存在")
    if request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
        raise HTTPException(403, "请求来源不受信任")
    headers = {"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN",
               "Cross-Origin-Resource-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}
    if path == "api/status":
        return JSONResponse({"current_mode": "websockets", "available_modes": ["websockets"],
                             "enable_dual_mode": False, "ui_layout": "default", "ui_layout_allowed": ["default"]},
                            headers=headers)
    root = desk_browser.assets_dir().resolve()
    target = (root / (path or "index.html")).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(404, "浏览器客户端资源不存在")
    return FileResponse(target, headers=headers)


@app.websocket(desk_browser.PREFIX + "{profile}/api/websockets")
async def desk_browser_socket(profile: str, websocket: WebSocket):
    owner = current_username(websocket.session)

    async def authorized() -> bool:
        return bool(owner and current_username(websocket.session) == owner and desk_browser.profile_id(owner) == profile
                    and desk_browser.browsers.session_allowed(websocket.session)
                    and await run_in_threadpool(lobby_desks.owned_desk, owner))

    if not owner or not websocket.headers.get("origin") or not _websocket_origin_allowed(websocket) or not await authorized():
        await websocket.close(code=4403)
        return
    async with desk_browser.browsers.connection(owner) as backend:
        if backend is None:
            await websocket.close(code=4404)
            return
        await remote_browser.stream(websocket, backend, authorized)


@app.get("/point-clouds", include_in_schema=False)
@app.get("/point-clouds/", include_in_schema=False)
async def point_clouds_page():
    return await _new_frontend_route("point-clouds")


@app.get("/icon.png", include_in_schema=False)
async def icon():
    """返回 HannisHub 图标，同时兼容各子页面引用。"""
    return FileResponse(ROOT_DIR / "model_manager" / "icon.png", media_type="image/png")


@app.get("/icon.svg", include_in_schema=False)
async def unified_icon():
    """返回统一红黑浏览器标签页图标。"""
    return FileResponse(ROOT_DIR / "frontend" / "app" / "icon.svg", media_type="image/svg+xml")


@app.get("/api/health")
async def health():
    """Hub 健康检查。"""
    return JSONResponse({"ok": True, "service": "hub"})


@app.get("/api/services")
async def services():
    """返回当前可用的子服务列表。"""
    return JSONResponse({"services": SERVICES})


@app.get("/api/ai-settings")
async def read_ai_settings():
    """读取多 AI 配置；密钥只返回是否已配置。"""
    return JSONResponse(ai_settings.get_public_ai_settings())


@app.put("/api/ai-settings")
async def update_ai_settings(payload: dict[str, Any] = Body(...)):
    """保存多 AI 配置到本地 ai_settings.json。"""
    return JSONResponse(ai_settings.save_ai_settings(payload))


@app.post("/api/ai-settings/test")
async def test_ai_settings_api(payload: dict[str, Any] = Body(default={})):
    """测试指定 OpenAI 兼容接口连接。"""
    return JSONResponse(await ai_settings.test_connection(payload.get("config_id")))


@app.post("/api/ai-settings/models")
async def discover_ai_models(payload: dict[str, Any] = Body(default={})):
    """探查指定 OpenAI 兼容接口的可用模型列表。"""
    return JSONResponse(await ai_settings.discover_models(payload.get("config_id")))


@app.post("/api/ai-settings/model-test")
async def test_ai_model(payload: dict[str, Any] = Body(...)):
    """使用指定 API 与模型发送一次最小请求，验证模型可用。"""
    return JSONResponse(await ai_settings.test_model(payload.get("model"), payload.get("config_id")))


@app.get("/api/ai-settings/usage")
async def read_ai_usage(config_id: str | None = None):
    """查询 AI 配置的剩余用量；无用量接口的服务返回不支持说明。"""
    return JSONResponse(await ai_settings.get_ai_usage_summaries(config_id))


@app.get("/api/chat-room/messages")
async def chat_room_messages(
    after: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    client_id: str = Query("", max_length=64),
    profiles_version: int = Query(-1),
    read_up_to: int = Query(0, ge=0),
    reads_version: Optional[int] = Query(None),
):
    """拉取聊天室消息与在线列表；携带 client_id 时同时作为在线心跳，并可上报已读位置、获取已读回执。"""
    return JSONResponse(await run_in_threadpool(
        chat_room.list_messages, after, limit, client_id, profiles_version, read_up_to, reads_version,
    ))


@app.put("/api/chat-room/profile")
async def chat_room_profile(request: Request, payload: dict[str, Any] = Body(...)):
    """登记当前浏览器的聊天室资料：已登录时绑定账号，名字与头像取自聊天大厅「我的房间」。"""
    username = current_username(request.session)
    return JSONResponse(await run_in_threadpool(chat_room.save_profile, payload, username))


@app.post("/api/chat-room/files")
async def chat_room_upload(request: Request):
    """以原始请求体上传聊天室附件（不超过 50 MB），文件名放在 x-file-name 头。"""
    return JSONResponse(await chat_room.save_upload(request))


@app.get("/api/chat-room/files/{file_id}")
async def chat_room_file(file_id: str, download: bool = Query(False)):
    """读取聊天室附件：常见位图内联显示，其余类型或 download=true 时强制下载。"""
    return _chat_attachment_response(chat_room.file_response_info(file_id, download), "private, max-age=31536000, immutable")


def _chat_attachment_response(info, cache_control: str) -> FileResponse:
    path, media_type, filename, disposition = info
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type=disposition,
        headers={
            # 禁止内容嗅探并以沙箱方式打开
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox",
        },
    )


@app.post("/api/chat-room/messages")
async def chat_room_post(request: Request, payload: dict[str, Any] = Body(...)):
    """以昵称发送一条聊天室消息。"""
    owner = _require_user(request)
    message = await run_in_threadpool(chat_room.post_message, payload)
    await _send_online_notice({"type": "chat-room"}, exclude=owner)
    return JSONResponse(message)


@app.delete("/api/chat-room/messages")
async def chat_room_clear():
    """清空聊天室记录。"""
    return JSONResponse(await run_in_threadpool(chat_room.clear_messages))


@app.get("/api/file-manager/settings")
async def file_manager_settings():
    """返回文件管理组件已暴露的顶层目录。"""
    roots = configured_roots()
    return JSONResponse({"roots": roots, "resolved_roots": [str(Path(root).expanduser().resolve()) for root in roots], "home_dir": str(Path.home().resolve())})


@app.put("/api/file-manager/settings")
async def update_file_manager_settings(payload: dict[str, Any] = Body(...)):
    """保存文件管理顶层目录；目录必须存在且仅允许绝对路径或 ~/。"""
    return JSONResponse({"roots": save_roots(payload.get("roots"))})


@app.get("/api/file-manager/directory")
async def file_manager_directory(
    root: int = Query(..., ge=0),
    path: str = Query("", max_length=4_096),
    refresh: bool = Query(False),
):
    """返回受限目录的直接子项；默认使用服务端目录缓存。"""
    return JSONResponse(await run_in_threadpool(list_directory, root, path, refresh=refresh))


@app.get("/api/file-manager/ply-files")
async def file_manager_ply_files(
    root: int = Query(..., ge=0),
    path: str = Query("", max_length=4_096),
    refresh: bool = Query(False),
):
    """返回当前目录及其所有子目录中的 PLY 文件。"""
    return JSONResponse(await run_in_threadpool(list_ply_files, root, path, refresh=refresh))


@app.get("/api/file-manager/markdown-files")
async def file_manager_markdown_files(
    root: int = Query(..., ge=0),
    path: str = Query("", max_length=4_096),
    refresh: bool = Query(False),
):
    """递归列出当前受限目录内的 Markdown 文档。"""
    return JSONResponse(await run_in_threadpool(list_markdown_files, root, path, refresh=refresh))


@app.get("/api/file-manager/markdown")
async def file_manager_markdown(
    root: int = Query(..., ge=0),
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """读取单个受限 Markdown 文档的 UTF-8 内容。"""
    return JSONResponse(await run_in_threadpool(read_markdown_file, root, path))


@app.get("/api/file-manager/date-search-folders")
async def file_manager_date_search_folders():
    """返回按日期查找 PLY 的项目目录。"""
    return JSONResponse({"folders": await run_in_threadpool(date_search_folders)})


@app.put("/api/file-manager/date-search-folders")
async def update_file_manager_date_search_folders(payload: dict[str, Any] = Body(...)):
    """保存多个位于已开放范围内的项目目录。"""
    return JSONResponse({"folders": await run_in_threadpool(save_date_search_folders, payload.get("folders"))})


@app.post("/api/file-manager/ply-by-date")
async def file_manager_ply_by_date(payload: dict[str, Any] = Body(...)):
    """在已保存的项目目录中按日期范围与可选迭代规则查找 PLY。"""
    if "start_date" in payload or "end_date" in payload:
        return JSONResponse(await run_in_threadpool(search_ply_by_range, payload.get("start_date"),
                                                     payload.get("end_date"), payload.get("iteration_mode", "latest"),
                                                     payload.get("iteration"), payload.get("refresh", False)))
    return JSONResponse(await run_in_threadpool(search_ply_by_date, payload.get("date"), payload.get("iteration", 40000)))


@app.post("/api/file-manager/sync")
async def file_manager_sync(payload: dict[str, Any] = Body(default_factory=dict)):
    """递归预读所选项目的目录列表。"""
    return JSONResponse(await run_in_threadpool(sync_roots, payload.get("targets")))


@app.post("/api/file-manager/git-pull")
async def file_manager_git_pull(payload: dict[str, Any] = Body(...)):
    """拉取收藏项目目录的最新 Git 提交，并返回 LIHAN/DOC 检查结果。"""
    return JSONResponse(await run_in_threadpool(pull_project_updates, payload.get("root"), payload.get("path")))


@app.get("/api/file-manager/favorites")
async def file_manager_favorites():
    """读取当前已开放目录中的收藏。"""
    return JSONResponse({"favorites": await run_in_threadpool(list_favorites)})


@app.post("/api/file-manager/favorites")
async def create_file_manager_favorite(payload: dict[str, Any] = Body(...)):
    """收藏一个已开放目录。"""
    return JSONResponse({"favorites": await run_in_threadpool(add_favorite, payload.get("root"), payload.get("path"), payload.get("name"))})


@app.patch("/api/file-manager/favorites/{favorite_id}")
async def update_file_manager_favorite(favorite_id: str, payload: dict[str, Any] = Body(...)):
    """修改收藏的显示名称。"""
    return JSONResponse({"favorites": await run_in_threadpool(rename_favorite, favorite_id, payload.get("name"))})


@app.delete("/api/file-manager/favorites/{favorite_id}")
async def remove_file_manager_favorite(favorite_id: str):
    """删除指定收藏。"""
    return JSONResponse({"favorites": await run_in_threadpool(delete_favorite, favorite_id)})


@app.post("/api/file-manager/upload")
async def file_manager_upload(
    request: Request,
    root: int = Query(..., ge=0),
    path: str = Query("", max_length=4_096),
    overwrite: bool = Query(False),
):
    """以原始请求体上传单个文件到当前受限目录，文件相对路径放在 x-file-path 头。"""
    file_path = unquote(request.headers.get("x-file-path", ""))
    return JSONResponse(await upload_file_to_directory(root, path, file_path, request, overwrite=overwrite))


@app.post("/api/file-manager/uploads")
async def file_manager_upload_init(
    request: Request,
    root: int = Query(..., ge=0),
    path: str = Query("", max_length=4_096),
    payload: dict[str, Any] = Body(...),
):
    """创建分片上传会话，提交 file_path、size、chunk_size 与 overwrite。"""
    return JSONResponse(await run_in_threadpool(init_chunked_upload, root, path, payload, request))


@app.put("/api/file-manager/uploads/{upload_id}/chunks/{index}")
async def file_manager_upload_chunk(request: Request, upload_id: str, index: int):
    """以原始请求体写入指定序号的分片。"""
    return JSONResponse(await upload_chunk(upload_id, index, request))


@app.post("/api/file-manager/uploads/{upload_id}/complete")
async def file_manager_upload_complete(request: Request, upload_id: str):
    """校验分片完整并合并为目标文件。"""
    return JSONResponse(await run_in_threadpool(complete_chunked_upload, upload_id, request))


@app.delete("/api/file-manager/uploads/{upload_id}")
async def file_manager_upload_abort(request: Request, upload_id: str, reason: str = Query("", max_length=200)):
    """取消分片上传并删除临时文件。"""
    return JSONResponse(await run_in_threadpool(abort_chunked_upload, upload_id, request, reason))


@app.get("/api/ocr/records")
async def get_ocr_records(request: Request):
    """读取当前用户的 OCR 识别记录。"""
    username = ocr_records.request_username(request)
    return JSONResponse({"records": await run_in_threadpool(ocr_records.list_records, username)})


@app.post("/api/ocr/records")
async def create_ocr_record(
    request: Request,
    task: str = Query("document", max_length=16),
    fields: str = Query("", max_length=ocr_records.MAX_FIELDS_LENGTH),
    question: str = Query("", max_length=ocr_records.MAX_QUESTION_LENGTH),
):
    """以原始请求体上传图片或 PDF（文件名放在 x-file-name 头），创建记录并在后台识别。"""
    return JSONResponse({"record": await ocr_records.create_record(request, task, fields, question)})


@app.get("/api/ocr/records/{record_id}/text")
async def get_ocr_record_text(request: Request, record_id: str):
    """读取一条已完成记录的识别结果。"""
    username = ocr_records.request_username(request)
    return JSONResponse(await run_in_threadpool(ocr_records.read_text, username, record_id))


@app.get("/api/ocr/records/{record_id}/source")
async def get_ocr_record_source(request: Request, record_id: str):
    """内联返回记录的原始文件，供页面预览。"""
    username = ocr_records.request_username(request)
    path, media_type, filename = await run_in_threadpool(ocr_records.source_path, username, record_id)
    return FileResponse(path, media_type=media_type, filename=filename, content_disposition_type="inline")


@app.patch("/api/ocr/records/{record_id}")
async def rename_ocr_record(request: Request, record_id: str, payload: dict[str, Any] = Body(...)):
    """重命名当前用户的识别记录。"""
    username = ocr_records.request_username(request)
    return JSONResponse({"record": await run_in_threadpool(ocr_records.rename_record, username, record_id, payload.get("name"))})


@app.delete("/api/ocr/records/{record_id}")
async def delete_ocr_record(request: Request, record_id: str):
    """删除已结束的识别记录及其文件。"""
    username = ocr_records.request_username(request)
    return JSONResponse({"record": await run_in_threadpool(ocr_records.delete_record, username, record_id)})


@app.get("/api/file-manager/download")
async def file_manager_download(
    root: int = Query(..., ge=0),
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """下载普通文件，或将文件夹打包为 ZIP 下载。"""
    return await run_in_threadpool(download_response, root, path)


@app.get("/api/file-manager/resource")
async def file_manager_resource(
    root: int = Query(..., ge=0),
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """返回受限目录中的原始资源，供 Markdown 内的相对图片与链接引用。"""
    file_path = resolve_file(root, path)
    return FileResponse(file_path, filename=file_path.name, content_disposition_type="inline", headers={"Cache-Control": "no-store"})


@app.get("/api/file-manager/preview/{root}/{path:path}")
async def file_manager_preview(root: int, path: str):
    """以保留目录层级的地址静态预览 HTML 及其相对资源，不执行脚本。"""
    file_path = await run_in_threadpool(resolve_file, root, path)
    return FileResponse(file_path, filename=file_path.name, content_disposition_type="inline", headers={
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox allow-same-origin; script-src 'none'; object-src 'none'; form-action 'none'",
    })


@app.post("/api/file-manager/html-preview-ticket")
async def file_manager_html_preview_ticket(request: Request, payload: dict = Body(...)):
    """为独立沙箱签发当前文档目录的短期只读预览票据。"""
    from server.html_preview import issue_ticket
    root = payload.get("root", 0)
    path = payload.get("path")
    connection_id = payload.get("connection_id", "local")
    if not isinstance(root, int) or root < 0 or not isinstance(path, str) or not isinstance(connection_id, str):
        raise HTTPException(status_code=422, detail="预览参数格式不正确")
    return JSONResponse(await run_in_threadpool(issue_ticket, current_username(request.session) or "", root, connection_id, path))


@app.get("/api/file-manager/html-preview/{token}/{path:path}")
async def file_manager_html_preview_resource(request: Request, token: str, path: str):
    """读取目录票据范围内的交互 HTML 或配套资源，不赋予登录会话。"""
    from server.html_preview import resource_response
    return await run_in_threadpool(resource_response, token, path, request.headers.get("range"))


@app.get("/api/file-manager/connections")
async def file_manager_connections():
    """返回文件管理可用的连接列表（包含本机与已保存的 SSH 服务器连接）。"""
    return JSONResponse({"connections": await run_in_threadpool(remote_files.list_file_connections)})


@app.get("/api/file-manager/common-directories")
async def file_manager_common_directories():
    """读取已保存的常用目录列表。"""
    return JSONResponse({"directories": await run_in_threadpool(remote_files.get_common_directories)})


@app.put("/api/file-manager/common-directories")
async def update_file_manager_common_directories(payload: dict[str, Any] = Body(...)):
    """保存常用目录列表。"""
    return JSONResponse({"directories": await run_in_threadpool(remote_files.save_common_directories, payload.get("directories"))})


@app.get("/api/file-manager/remote/{connection_id}/directory")
async def file_manager_remote_directory(
    connection_id: str,
    path: str = Query("", max_length=4_096),
):
    """返回远程服务器用户目录内指定路径的直接子项。"""
    return JSONResponse(await run_in_threadpool(remote_files.list_directory, connection_id, path))


@app.get("/api/file-manager/remote/{connection_id}/markdown")
async def file_manager_remote_markdown(
    connection_id: str,
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """读取远程服务器上的单个 Markdown 文档内容。"""
    return JSONResponse(await run_in_threadpool(remote_files.read_markdown, connection_id, path))


@app.get("/api/file-manager/remote/{connection_id}/download")
async def file_manager_remote_download(
    request: Request,
    connection_id: str,
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """经跳板流式下载远程服务器用户目录内的普通文件。"""
    return await run_in_threadpool(
        remote_files.file_response,
        connection_id,
        path,
        request.headers.get("range"),
        inline=False,
    )


@app.get("/api/file-manager/remote/{connection_id}/resource")
async def file_manager_remote_resource(
    request: Request,
    connection_id: str,
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """返回远程服务器中的原始资源（供 Markdown 内联图片等引用）。"""
    return await run_in_threadpool(
        remote_files.file_response,
        connection_id,
        path,
        request.headers.get("range"),
        inline=True,
    )


@app.get("/api/file-manager/remote/{connection_id}/preview/{path:path}")
async def file_manager_remote_preview(request: Request, connection_id: str, path: str):
    """经受限远端资源接口静态预览 HTML 及其相对资源，不执行脚本。"""
    response = await run_in_threadpool(remote_files.file_response, connection_id, path, request.headers.get("range"), inline=True)
    response.headers["Content-Security-Policy"] = "sandbox allow-same-origin; script-src 'none'; object-src 'none'; form-action 'none'"
    return response


@app.post("/api/file-manager/remote/{connection_id}/upload")
async def file_manager_remote_upload(
    request: Request,
    connection_id: str,
    path: str = Query("", max_length=4_096),
    overwrite: bool = Query(False),
):
    """以原始请求体上传小文件到远程服务器目录，相对路径放在 x-file-path 头。"""
    file_path = unquote(request.headers.get("x-file-path", ""))
    return JSONResponse(await remote_files.upload_file(connection_id, path, file_path, request, overwrite=overwrite))


@app.post("/api/file-manager/remote/{connection_id}/uploads")
async def file_manager_remote_upload_init(
    request: Request,
    connection_id: str,
    path: str = Query("", max_length=4_096),
    payload: dict[str, Any] = Body(...),
):
    """在远程服务器上创建分片上传会话。"""
    return JSONResponse(await run_in_threadpool(remote_files.init_chunked_upload, connection_id, path, payload, request))


@app.put("/api/file-manager/remote/{connection_id}/uploads/{upload_id}/chunks/{index}")
async def file_manager_remote_upload_chunk(
    request: Request,
    connection_id: str,
    upload_id: str,
    index: int,
):
    """写入远程分片。"""
    return JSONResponse(await remote_files.upload_chunk(upload_id, index, request))


@app.post("/api/file-manager/remote/{connection_id}/uploads/{upload_id}/complete")
async def file_manager_remote_upload_complete(
    request: Request,
    connection_id: str,
    upload_id: str,
):
    """在远程服务器合并分片文件。"""
    return JSONResponse(await run_in_threadpool(remote_files.complete_chunked_upload, upload_id, request))


@app.delete("/api/file-manager/remote/{connection_id}/uploads/{upload_id}")
async def file_manager_remote_upload_abort(
    request: Request,
    connection_id: str,
    upload_id: str,
    reason: str = Query("", max_length=200),
):
    """取消远程分片上传并清理临时文件。"""
    return JSONResponse(await run_in_threadpool(remote_files.abort_chunked_upload, upload_id, request, reason))


@app.get("/api/chat-lobby/private-chat/contacts")
async def private_contacts(request: Request):
    """读取私聊联系人及未读数。"""
    return await run_in_threadpool(private_chat.contacts, _require_user(request))


@app.get("/api/chat-lobby/private-chat/{contact}/messages")
async def private_messages(contact: str, request: Request, before: int = 0):
    """分页读取当前账号的私聊。"""
    return await run_in_threadpool(private_chat.messages, _require_user(request), contact, before)


@app.post("/api/chat-lobby/private-chat/{contact}/open")
async def private_open(contact: str, request: Request, payload: dict[str, Any] = Body(...)):
    """验证当前能否向该联系人发消息：面对面、自己的工位电脑，或对方近期发来过消息（任意位置可回复）。"""
    owner = _require_user(request)
    peer = await run_in_threadpool(private_chat.peer_for, owner, contact)
    allowed = await run_in_threadpool(private_chat.available, owner, peer, payload.get("source"), payload.get("opening", False))
    return {"allowed": allowed}


@app.post("/api/chat-lobby/private-chat/{contact}/messages")
async def private_send(contact: str, request: Request, payload: dict[str, Any] = Body(...)):
    """私聊落库后定向通知双方。"""
    owner = _require_user(request)
    result = await run_in_threadpool(private_chat.send, owner, contact, payload)
    peer = await run_in_threadpool(private_chat.peer_for, owner, contact)
    lobby_presence.presence.notify_private({owner, peer})
    await _send_online_notice({"type": "private-chat"}, include={peer})
    return result


@app.post("/api/chat-lobby/private-chat/{contact}/files")
async def private_upload(contact: str, request: Request, source: str):
    """校验发送资格并上传仅可用于当前会话的附件。"""
    scope = await run_in_threadpool(private_chat.upload_scope, _require_user(request), contact, source)
    return JSONResponse(await chat_room.save_upload(request, directory=private_chat.files_dir(), scope=scope))


@app.get("/api/chat-lobby/private-chat/{contact}/files/{file_id}")
async def private_file(contact: str, file_id: str, request: Request, download: bool = False):
    """只允许会话双方读取已发送的附件。"""
    info = await run_in_threadpool(private_chat.file_response_info, _require_user(request), contact, file_id, download)
    return _chat_attachment_response(info, "private, no-store")


@app.put("/api/chat-lobby/private-chat/{contact}/read")
async def private_read(contact: str, request: Request, payload: dict[str, Any] = Body(...)):
    """单调更新已读位置。"""
    owner = _require_user(request)
    seq = payload.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise HTTPException(400, "已读位置无效")
    await run_in_threadpool(private_chat.read, owner, contact, seq)
    lobby_presence.presence.notify_private({owner})
    return {"ok": True}


@app.get("/api/chat-lobby/profile")
async def chat_lobby_profile(request: Request):
    """读取当前账号在聊天大厅中的名字、像素形象与聊天头像。"""
    username = current_username(request.session)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return JSONResponse(await run_in_threadpool(lobby_profile.get_profile, username))


@app.put("/api/chat-lobby/profile")
async def chat_lobby_profile_save(request: Request, payload: dict[str, Any] = Body(...)):
    """保存当前账号在聊天大厅中的名字、像素形象与聊天头像（photo 可省略以保留原头像）。"""
    username = current_username(request.session)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    profile = await run_in_threadpool(lobby_profile.save_profile, username, payload)
    # 在线时通知同场的其他人刷新名字与形象；聊天室资料表随之换代，各窗口拉取新名字与头像
    lobby_presence.presence.update_profile(username, profile)
    await run_in_threadpool(chat_room.bump_profiles_version)
    return JSONResponse(profile)


def _require_user(request: Request) -> str:
    username = current_username(request.session)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    return username


@app.get("/api/chat-lobby/desks")
async def chat_lobby_desks(request: Request):
    """聊天大厅工位归属：已认领工位的显示名字、是否为自己的，以及自己的工位编号。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(lobby_desks.desk_state, username))


@app.put("/api/chat-lobby/desks/mine")
async def chat_lobby_desk_claim(request: Request, payload: dict[str, Any] = Body(...)):
    """认领工位（已有工位时换到新工位）；工位已被别人认领时返回 409。"""
    username = _require_user(request)
    state = await run_in_threadpool(lobby_desks.claim, username, payload.get("desk"))
    lobby_presence.presence.notify_desks()
    return JSONResponse(state)


@app.delete("/api/chat-lobby/desks/mine")
async def chat_lobby_desk_release(request: Request):
    """退还自己的工位。"""
    username = _require_user(request)
    state = await run_in_threadpool(lobby_desks.release, username)
    lobby_presence.presence.notify_desks()
    return JSONResponse(state)


@app.get("/api/chat-lobby/notes")
async def chat_lobby_notes(request: Request):
    """聊天大厅留言板：全部便签（最新在前）与当前账号能否撕掉别人的便签。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(lobby_notes.list_notes, username))


@app.post("/api/chat-lobby/notes")
async def chat_lobby_note_post(request: Request, payload: dict[str, Any] = Body(...)):
    """在留言板贴一张便签。"""
    username = _require_user(request)
    note = await run_in_threadpool(lobby_notes.post_note, username, payload)
    lobby_presence.presence.notify_all("notes")
    return JSONResponse(note)


@app.delete("/api/chat-lobby/notes/{note_id}")
async def chat_lobby_note_delete(note_id: str, request: Request):
    """撕掉自己的便签（管理员可撕掉任何一张）。"""
    username = _require_user(request)
    await run_in_threadpool(lobby_notes.delete_note, username, note_id)
    lobby_presence.presence.notify_all("notes")
    return JSONResponse({"ok": True})


class LinkupSettings(BaseModel):
    enabled: StrictBool


@app.get("/api/chat-lobby/linkup/settings")
def read_linkup_settings(request: Request):
    """读取所有账号共用的连连看开关，旧配置默认开启。"""
    _require_user(request)
    config = get_settings_section("linkup")
    enabled = not isinstance(config, dict) or config.get("enabled") is not False
    return JSONResponse({"enabled": enabled}, headers={"Cache-Control": "no-store"})


@app.put("/api/chat-lobby/linkup/settings")
def update_linkup_settings(request: Request, settings: LinkupSettings):
    """仅管理员可以修改连连看开关。"""
    if not is_terminal_admin(_require_user(request)):
        raise HTTPException(status_code=403, detail="仅管理员可以修改连连看设置")
    update_settings_section("linkup", settings.model_dump())
    return JSONResponse(settings.model_dump(), headers={"Cache-Control": "no-store"})


@app.get("/api/chat-lobby/linkup")
async def chat_lobby_linkup_board(request: Request):
    """大厅街机连连看排行榜：闯关总榜、今日挑战榜与自己的最好成绩；day 为服务器今天的日期。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(lobby_linkup.board, username))


@app.post("/api/chat-lobby/linkup/scores")
async def chat_lobby_linkup_submit(request: Request, payload: dict[str, Any] = Body(...)):
    """提交一局连连看成绩（闯关或每日挑战），只保留每人最高分。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(lobby_linkup.submit, username, payload))


@app.get("/api/feature-requests")
async def feature_request_list(request: Request):
    """功能改进建议板：全部建议（最新在前）与当前账号能否管理（改状态、删除任意一条）。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(feature_requests.list_requests, username))


@app.post("/api/feature-requests")
async def feature_request_post(request: Request, payload: dict[str, Any] = Body(...)):
    """提交一条功能改进建议。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(feature_requests.post_request, username, payload))


@app.patch("/api/feature-requests/{item_id}")
async def feature_request_status(item_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """管理员修改建议状态。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(feature_requests.set_status, username, item_id, payload))


@app.delete("/api/feature-requests/{item_id}")
async def feature_request_delete(item_id: str, request: Request):
    """删除自己提的建议（管理员可删除任何一条）。"""
    username = _require_user(request)
    await run_in_threadpool(feature_requests.delete_request, username, item_id)
    return JSONResponse({"ok": True})


@app.get("/api/prompt-lobby")
async def prompt_lobby_list(request: Request):
    """提示词大厅：返回当前账号的全部自定义 Label 与收集的提示词。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(prompt_lobby.list_lobby, username))


@app.post("/api/prompt-lobby/labels")
async def prompt_lobby_create_label(request: Request, payload: dict[str, Any] = Body(...)):
    """新建提示词大厅 Label。"""
    username = _require_user(request)
    return JSONResponse(
        await run_in_threadpool(prompt_lobby.create_label, username, payload),
        status_code=201,
    )


@app.put("/api/prompt-lobby/labels/{label_id}")
async def prompt_lobby_update_label(label_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """修改提示词大厅 Label 名称或颜色。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(prompt_lobby.update_label, username, label_id, payload))


@app.delete("/api/prompt-lobby/labels/{label_id}")
async def prompt_lobby_delete_label(label_id: str, request: Request):
    """删除提示词大厅 Label，并从已关联提示词中移除该标签。"""
    username = _require_user(request)
    await run_in_threadpool(prompt_lobby.delete_label, username, label_id)
    return JSONResponse({"ok": True})


@app.post("/api/prompt-lobby/items")
async def prompt_lobby_create_item(request: Request, payload: dict[str, Any] = Body(...)):
    """在提示词大厅新增一条收集的提示词。"""
    username = _require_user(request)
    return JSONResponse(
        await run_in_threadpool(prompt_lobby.create_item, username, payload),
        status_code=201,
    )


@app.put("/api/prompt-lobby/items/{item_id}")
async def prompt_lobby_update_item(item_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """修改提示词大厅中的提示词。"""
    username = _require_user(request)
    return JSONResponse(await run_in_threadpool(prompt_lobby.update_item, username, item_id, payload))


@app.delete("/api/prompt-lobby/items/{item_id}")
async def prompt_lobby_delete_item(item_id: str, request: Request):
    """删除提示词大厅中的提示词。"""
    username = _require_user(request)
    await run_in_threadpool(prompt_lobby.delete_item, username, item_id)
    return JSONResponse({"ok": True})


def _require_todo_user(request: Request) -> str:
    """工位待办身份校验：支持浏览器登录会话或待办专属 Bearer API Key。"""
    username = current_username(request.session)
    if username:
        return username
    api_user = request.scope.get("todo_api_user")
    if isinstance(api_user, str) and api_user:
        return api_user
    raise HTTPException(status_code=401, detail="未登录或会话已过期")


@app.exception_handler(todos.TodoFieldError)
async def todo_field_error_handler(_request: Request, exc: todos.TodoFieldError):
    return JSONResponse(
        {"detail": exc.detail, "error": exc.message, "field": exc.field},
        status_code=400,
    )


@app.get("/api/todos/api-key")
async def todo_api_key_get(request: Request):
    """获取当前账号的待办 API 密钥（仅限浏览器登录会话访问；未生成时自动创建）。"""
    username = _require_user(request)
    token = await run_in_threadpool(todos.get_or_create_api_token, username)
    return JSONResponse({"api_key": token, "username": username})


@app.post("/api/todos/api-key/rotate")
async def todo_api_key_rotate(request: Request):
    """重新生成当前账号的待办 API 密钥（仅限浏览器登录会话访问），旧密钥立即失效。"""
    username = _require_user(request)
    token = await run_in_threadpool(todos.rotate_api_token, username)
    return JSONResponse({"api_key": token, "username": username})


@app.get("/api/todos")
async def todo_list(
    request: Request,
    space: str | None = None,
    done: bool | None = None,
    status: str | None = None,
    list_name: str | None = Query(default=None, alias="list"),
    priority: int | None = None,
    q: str | None = None,
    today: str | None = None,
):
    """当前账号的工位待办与分区；支持按分区、完成状态、执行状态、清单、优先级、关键词与今天筛选。"""
    username = _require_todo_user(request)
    if any(value is not None for value in (space, done, status, list_name, priority, q, today)):
        return JSONResponse(
            await run_in_threadpool(
                todos.query_overview,
                username,
                space=space,
                done=done,
                status=status,
                list_name=list_name,
                priority=priority,
                q=q,
                today=today,
            )
        )
    return JSONResponse(await run_in_threadpool(todos.overview, username))


@app.get("/api/todos/spaces")
async def todo_space_list(request: Request):
    """获取当前账号的全部待办分区。"""
    username = _require_todo_user(request)
    return JSONResponse({"spaces": await run_in_threadpool(todos.list_spaces, username)})


@app.post("/api/todos/spaces")
async def todo_space_create(request: Request, payload: dict[str, Any] = Body(...)):
    """新建待办分区（name），排在最后。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.create_space, username, payload))


@app.post("/api/todos/spaces/reorder")
async def todo_space_reorder(request: Request, payload: dict[str, Any] = Body(...)):
    """按给定的分区编号顺序排列分区。"""
    username = _require_todo_user(request)
    ids = payload.get("ids") if isinstance(payload, dict) else None
    return JSONResponse({"spaces": await run_in_threadpool(todos.reorder_spaces, username, ids)})


@app.patch("/api/todos/spaces/{space_id}")
async def todo_space_rename(space_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """重命名待办分区。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.rename_space, username, space_id, payload))


@app.delete("/api/todos/spaces/{space_id}")
async def todo_space_delete(space_id: str, request: Request, move_to: str = "", delete_todos: bool = False):
    """删除待办分区；分区里还有待办时需给出 move_to（移到的分区）或 delete_todos=true（一并删除）。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.delete_space, username, space_id, move_to or None, delete_todos))


@app.post("/api/todos")
async def todo_create(request: Request, payload: dict[str, Any] = Body(...), today: str | None = None):
    """新建待办。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.create_todo, username, payload, today=today))


@app.post("/api/todos/batch-update")
async def todo_batch_update(request: Request, payload: dict[str, Any] = Body(...), today: str | None = None):
    """原子批量更新待办（最多 50 条，可选同时追加进度记录）；任一条非法整批回滚返回 400。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.batch_update, username, payload, today=today))


@app.post("/api/todos/reorder")
async def todo_reorder(request: Request, payload: dict[str, Any] = Body(...)):
    """按给定的待办编号顺序重排。"""
    username = _require_todo_user(request)
    return JSONResponse({"todos": await run_in_threadpool(todos.reorder, username, payload.get("ids"))})


@app.post("/api/todos/clear-completed")
async def todo_clear_completed(request: Request, payload: dict[str, Any] = Body(default={})):
    """删除已完成的待办；可只清理某个清单（list）或某个分区（space）。"""
    username = _require_todo_user(request)
    list_name = payload.get("list") if isinstance(payload, dict) and isinstance(payload.get("list"), str) else None
    space = payload.get("space") if isinstance(payload, dict) and isinstance(payload.get("space"), str) else None
    return JSONResponse({"deleted": await run_in_threadpool(todos.clear_completed, username, list_name, space)})


@app.get("/api/todos/{todo_id}")
async def todo_detail(todo_id: str, request: Request, today: str | None = None):
    """获取单条待办详情。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.get_todo, username, todo_id, today=today))


@app.patch("/api/todos/{todo_id}")
async def todo_update(todo_id: str, request: Request, payload: dict[str, Any] = Body(...), today: str | None = None):
    """修改待办的部分字段（标题、备注、清单、优先级、截止日期、今天、完成、状态、子任务、排序、分区）。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.update_todo, username, todo_id, payload, today=today))


@app.post("/api/todos/{todo_id}/progress")
async def todo_add_progress(todo_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """为自己的待办添加一条进度记录，可选同时更新执行状态或标记完成。"""
    username = _require_todo_user(request)
    if not isinstance(payload, dict):
        raise todos.TodoFieldError("body", "请求格式不正确")
    unknown = [key for key in payload if key not in {"text", "status", "done"}]
    if unknown:
        raise todos.TodoFieldError(unknown[0], f"不支持的字段：{', '.join(unknown)}")
    return JSONResponse(
        await run_in_threadpool(
            todos.add_progress_with_status,
            username,
            todo_id,
            payload.get("text"),
            payload.get("status"),
            payload.get("done"),
        ),
    )


@app.patch("/api/todos/{todo_id}/progress/{progress_id}")
async def todo_update_progress(
    todo_id: str,
    progress_id: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
    today: str | None = None,
):
    """编辑指定进度记录的文本，返回更新后的待办。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.update_progress, username, todo_id, progress_id, payload, today=today))


@app.delete("/api/todos/{todo_id}/progress/{progress_id}")
async def todo_delete_progress(
    todo_id: str,
    progress_id: str,
    request: Request,
    today: str | None = None,
):
    """删除指定进度记录，返回更新后的待办。"""
    username = _require_todo_user(request)
    return JSONResponse(await run_in_threadpool(todos.delete_progress, username, todo_id, progress_id, today=today))


@app.delete("/api/todos/{todo_id}")
async def todo_delete(todo_id: str, request: Request):
    """删除待办。"""
    username = _require_todo_user(request)
    await run_in_threadpool(todos.delete_todo, username, todo_id)
    return JSONResponse({"ok": True})


@app.websocket("/api/chat-lobby/ws")
async def chat_lobby_socket(websocket: WebSocket):
    """聊天大厅多人同步通道：上报自己的位置，接收公共房间内其他人的位置、形象与上下线。"""
    username = current_username(websocket.session)
    if not username or not _websocket_origin_allowed(websocket):
        await websocket.close(code=lobby_presence.CLOSE_FORBIDDEN)
        return
    await lobby_presence.presence.serve(websocket, username, _notify_lobby_speech)


@app.get("/api/point-clouds/file")
async def point_cloud_file(
    root: int = Query(..., ge=0),
    path: str = Query(..., min_length=1, max_length=4_096),
):
    """兼容旧版点云文件地址，返回受限目录内的原始文件。"""
    file_path = resolve_cloud_file(root, path)
    return FileResponse(file_path, filename=file_path.name, headers={"Cache-Control": "no-store"})


@app.get("/api/auth/status")
async def auth_status(request: Request):
    """查询登录状态和管理员初始化状态。"""
    username = current_username(request.session)
    return JSONResponse(
        {
            "authenticated": bool(username),
            "configured": is_configured(),
            "username": username,
            "terminal_permissions": terminal_permissions(username),
            "terminal": terminal_account(username) is not None,
            "role": account_role(username) if username else None,
        }
    )


class NetworkRecoverySettings(BaseModel):
    enabled: Optional[StrictBool] = None
    reconnect_minutes: Optional[StrictInt] = None
    reboot_hours: Optional[StrictInt] = None
    reboot_on_wan_down: Optional[StrictBool] = None
    probe_targets: Optional[list[str]] = None


def _network_recovery_status() -> dict[str, Any]:
    config = network_recovery.normalize_config(get_settings_section(network_recovery.SETTINGS_SECTION))
    state = network_recovery.read_object(network_recovery.state_path())
    fields = (
        "interface", "authorized", "checked_at", "status", "lan_status", "connectivity",
        "address", "gateway", "wan_ok", "wan_total", "outage_seconds", "next_reboot_seconds",
        "reboot_blocked", "reboot_streak", "last_reconnect", "last_reboot",
    )
    monitor = {field: state.get(field) for field in fields} if state else None
    settings = {key: config[key] for key in network_recovery.DEFAULTS}
    return {"enabled": config["enabled"], "settings": settings, "monitor": monitor}


@app.get("/api/network-recovery")
def read_network_recovery(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="本机网络恢复仅对管理员开放")
    return JSONResponse(_network_recovery_status(), headers={"Cache-Control": "no-store"})


@app.put("/api/network-recovery")
def update_network_recovery(request: Request, settings: NetworkRecoverySettings):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="本机网络恢复仅对管理员开放")
    changes = settings.model_dump(exclude_none=True)
    for key, (low, high) in network_recovery.LIMITS.items():
        if key in changes and not low <= changes[key] <= high:
            label = {"reconnect_minutes": "重连等待（分钟）", "reboot_hours": "重启等待（小时）"}[key]
            raise HTTPException(status_code=400, detail=f"{label}需在 {low}–{high} 之间")
    if "probe_targets" in changes:
        targets = [target.strip() for target in changes["probe_targets"] if target.strip()]
        if not 0 < len(targets) <= network_recovery.MAX_PROBE_TARGETS:
            raise HTTPException(status_code=400, detail=f"外网探测目标需为 1–{network_recovery.MAX_PROBE_TARGETS} 个")
        try:
            for target in targets:
                network_recovery.parse_target(target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        changes["probe_targets"] = targets
    current = network_recovery.normalize_config(get_settings_section(network_recovery.SETTINGS_SECTION))
    updated = {**current, **changes}
    if updated != current:
        # 只有开关切换才重新计算连续断网时长，调整阈值不打断正在进行的计时。
        if updated["enabled"] != current["enabled"]:
            updated["revision"] = secrets.token_hex(8)
        update_settings_section(network_recovery.SETTINGS_SECTION, updated)
    return JSONResponse(_network_recovery_status(), headers={"Cache-Control": "no-store"})


# ---------- 轻量 HTTP 正向代理 ----------


class HttpProxySettingsPayload(BaseModel):
    enabled: Optional[StrictBool] = None
    tls_enabled: Optional[StrictBool] = None
    host: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    password: Optional[str] = None
    public_host: Optional[str] = None
    public_port: Optional[int] = None


@app.get("/api/http-proxy")
def read_http_proxy(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="代理服务仅对管理员开放")
    return JSONResponse(http_proxy.proxy_service.status_snapshot(), headers={"Cache-Control": "no-store"})


@app.put("/api/http-proxy")
async def update_http_proxy(request: Request, payload: HttpProxySettingsPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="代理服务仅对管理员开放")
    try:
        snapshot = await http_proxy.proxy_service.apply_config(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@app.post("/api/http-proxy/rotate-password")
async def rotate_http_proxy_password(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="代理服务仅对管理员开放")
    snapshot = await http_proxy.proxy_service.rotate_password()
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@app.get("/api/http-proxy/ca-cert")
async def download_http_proxy_ca_cert(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="代理服务仅对管理员开放")
    cfg = http_proxy.proxy_service.status_snapshot()["config"]
    try:
        cert_bytes = await run_in_threadpool(http_proxy.get_ca_cert_bytes, cfg.get("public_host", ""))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"生成根证书失败：{exc}") from exc
    return Response(
        content=cert_bytes,
        media_type="application/x-x509-ca-cert",
        headers={
            "Content-Disposition": 'attachment; filename="hannishub-proxy-ca.crt"',
            "Cache-Control": "no-store",
        },
    )


# ---------- LLM API 中转站 ----------


class LlmRelaySettingsPayload(BaseModel):
    enabled: Optional[StrictBool] = None
    upstream_base_url: Optional[str] = None
    upstream_api_key: Optional[str] = None
    relay_api_key: Optional[str] = None
    public_base_url: Optional[str] = None
    timeout_seconds: Optional[int] = None
    idle_stop_minutes: Optional[int] = None
    enabled_provider_ids: Optional[list[str]] = None
    asr_enabled: Optional[StrictBool] = None
    asr_upstream_base_url: Optional[str] = None
    asr_upstream_api_key: Optional[str] = None
    asr_default_model: Optional[str] = None
    prompts_enabled: Optional[StrictBool] = None


class LlmRelayAsrTestPayload(BaseModel):
    asr_upstream_base_url: Optional[str] = None
    asr_upstream_api_key: Optional[str] = None
    asr_default_model: Optional[str] = None


class LlmRelayTestPayload(BaseModel):
    mode: str = "models"
    upstream_base_url: Optional[str] = None
    upstream_api_key: Optional[str] = None
    provider_id: Optional[str] = None
    model: Optional[str] = None
    message: Optional[str] = None


class RelayRemoteStartPayload(BaseModel):
    host: Optional[str] = None
    gpu_index: Optional[StrictInt] = None
    force: StrictBool = False


class RelayRemoteStopPayload(BaseModel):
    host: Optional[str] = None


@app.get("/api/llm-relay")
def read_llm_relay(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站仅对管理员开放")
    return JSONResponse(llm_relay.relay_service.status_snapshot(), headers={"Cache-Control": "no-store"})


@app.put("/api/llm-relay")
def update_llm_relay(request: Request, payload: LlmRelaySettingsPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站仅对管理员开放")
    try:
        snapshot = llm_relay.relay_service.apply_config(payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@app.post("/api/llm-relay/rotate-key")
def rotate_llm_relay_key(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站仅对管理员开放")
    snapshot = llm_relay.relay_service.rotate_api_key()
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@app.post("/api/llm-relay/test")
async def test_llm_relay(request: Request, payload: LlmRelayTestPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站仅对管理员开放")
    try:
        result = await llm_relay.relay_service.test_upstream(
            mode=payload.mode,
            upstream_base_url=payload.upstream_base_url,
            upstream_api_key=payload.upstream_api_key,
            provider_id=payload.provider_id,
            model=payload.model,
            message=payload.message,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/llm-relay/test-asr")
async def test_llm_relay_asr(request: Request, payload: LlmRelayAsrTestPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站仅对管理员开放")
    try:
        result = await llm_relay.relay_service.test_asr_upstream(
            asr_upstream_base_url=payload.asr_upstream_base_url,
            asr_upstream_api_key=payload.asr_upstream_api_key,
            asr_default_model=payload.asr_default_model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/api/llm-relay/remote/status")
async def read_relay_remote_status(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="远端模型控制仅对管理员开放")
    snapshot = await relay_remote.inspect_cluster()
    return JSONResponse(snapshot, headers={"Cache-Control": "no-store"})


@app.post("/api/llm-relay/remote/start")
async def start_relay_remote(request: Request, payload: RelayRemoteStartPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="远端模型控制仅对管理员开放")
    try:
        result = await relay_remote.start_remote_llama(
            host_alias=payload.host,
            gpu_index=payload.gpu_index,
            force=payload.force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/llm-relay/remote/stop")
async def stop_relay_remote(request: Request, payload: RelayRemoteStopPayload):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="远端模型控制仅对管理员开放")
    try:
        result = await relay_remote.stop_remote_llama(host_alias=payload.host)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/api/llm-relay/remote/logs")
async def read_relay_remote_logs(
    request: Request,
    host: Optional[str] = Query(default=None),
    lines: int = Query(default=80, ge=10, le=500),
):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="远端模型控制仅对管理员开放")
    try:
        result = await relay_remote.read_remote_logs(host_alias=host, lines=lines)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.api_route("/relay", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
@app.api_route("/relay/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def relay_llm_request(request: Request, path: str = ""):
    return await llm_relay.relay_service.forward(request, path)


@app.get("/relay-webui", include_in_schema=False)
async def relay_webui_root(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站 WebUI 仅对管理员开放")
    return RedirectResponse(url="/relay-webui/", status_code=307)


@app.api_route("/relay-webui/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"], include_in_schema=False)
async def relay_webui_proxy(request: Request, path: str = ""):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="中转站 WebUI 仅对管理员开放")
    return await llm_relay.relay_service.forward_webui(request, path)


# ---------- 在线广播通知 ----------

_notification_connections: set[WebSocket] = set()


@app.websocket("/api/notifications/ws")
async def notification_socket(websocket: WebSocket):
    if not current_username(websocket.session) or not _websocket_origin_allowed(websocket):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    _notification_connections.add(websocket)
    try:
        while (await websocket.receive())["type"] != "websocket.disconnect":
            pass
    finally:
        _notification_connections.discard(websocket)


async def _send_online_notice(
    payload: dict[str, Any], *, include: set[str] | None = None, exclude: str | None = None,
) -> list[str]:
    recipients = [
        (socket, owner)
        for socket in _notification_connections
        if (owner := current_username(socket.session))
        and owner != exclude and (include is None or owner in include)
    ]

    async def send(socket: WebSocket, owner: str) -> str | None:
        try:
            await asyncio.wait_for(socket.send_json(payload), timeout=2)
            return owner
        except (TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
            _notification_connections.discard(socket)
            return None

    return [owner for owner in await asyncio.gather(*(send(*recipient) for recipient in recipients)) if owner]


async def _notify_lobby_speech(name: str, text: str, recipients: set[str]) -> None:
    await _send_online_notice({
        "type": "lobby-say", "id": secrets.token_hex(16), "name": name, "text": text,
    }, include=recipients)


@app.post("/api/notifications/broadcast-test")
async def broadcast_test_notification(request: Request):
    if not is_terminal_admin(current_username(request.session)):
        raise HTTPException(status_code=403, detail="仅管理员可以发送广播通知")
    sent = await _send_online_notice({"id": secrets.token_hex(16)})
    return {"accounts": len(set(sent)), "connections": len(sent)}


# ---------- 网页终端（管理员与终端账号） ----------
# 管理员的 shell 以终端后台自身用户运行；终端账号的 shell 以绑定的 Linux 用户运行。
# 会话按归属账号隔离：列表、改名、关闭与 WebSocket 接入都由后台校验 owner。

def _require_terminal_admin(session: dict[str, Any]) -> str:
    username = current_username(session)
    if not is_terminal_admin(username):
        raise HTTPException(status_code=403, detail="仅管理员可访问")
    return str(username)


def _require_terminal_account(session: dict[str, Any]) -> tuple[str, str | None]:
    account = terminal_account(current_username(session))
    if not account:
        raise HTTPException(status_code=403, detail="当前账号没有终端权限")
    return account


def _websocket_origin_allowed(websocket: WebSocket) -> bool:
    """防止跨站 WebSocket 劫持：Origin 必须与 Host 一致，开发模式可额外放行。"""
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    host = websocket.headers.get("host", "")
    allowed = {f"http://{host}", f"https://{host}"}
    allowed.update(item.strip() for item in os.environ.get("HANNISHUB_DEV_ORIGINS", "").split(",") if item.strip())
    return origin in allowed


def _owner_query(owner: str) -> str:
    return "?" + urlencode({"owner": owner})


@app.get("/api/terminal/sessions")
async def terminal_list(request: Request):
    owner, _ = _require_terminal_account(request.session)
    return JSONResponse(await terminal_client.request("GET", "/sessions" + _owner_query(owner)))


@app.post("/api/terminal/sessions")
async def terminal_create(request: Request, payload: dict[str, Any] = Body(default_factory=dict)):
    owner, linux_user = _require_terminal_account(request.session)
    return JSONResponse(await terminal_client.request("POST", "/sessions", {"owner": owner, "linux_user": linux_user, "title": payload.get("title")}))


@app.get("/api/terminal/commands")
async def terminal_command_list(request: Request):
    """列出当前账号保存的终端命令组。"""
    username, _ = _require_terminal_account(request.session)
    return JSONResponse({"commands": await run_in_threadpool(terminal_commands.list_groups, username)})


@app.post("/api/terminal/commands")
async def terminal_command_create(request: Request, payload: dict[str, Any] = Body(...)):
    """保存一组可一键执行的终端命令。"""
    username, _ = _require_terminal_account(request.session)
    return JSONResponse({"command": await run_in_threadpool(terminal_commands.create_group, username, payload)})


@app.patch("/api/terminal/commands/{command_id}")
async def terminal_command_update(command_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    """修改自己的终端命令组。"""
    username, _ = _require_terminal_account(request.session)
    return JSONResponse({"command": await run_in_threadpool(terminal_commands.update_group, username, command_id, payload)})


@app.delete("/api/terminal/commands/{command_id}")
async def terminal_command_delete(command_id: str, request: Request):
    """删除自己的终端命令组。"""
    username, _ = _require_terminal_account(request.session)
    await run_in_threadpool(terminal_commands.delete_group, username, command_id)
    return JSONResponse({"ok": True})


@app.post("/api/terminal/commands/{command_id}/run")
async def terminal_command_run(command_id: str, request: Request):
    """一键新建终端并按顺序执行已保存命令。"""
    owner, linux_user = _require_terminal_account(request.session)
    group = await run_in_threadpool(terminal_commands.get_group, owner, command_id)
    return JSONResponse(await terminal_client.request("POST", "/run", {"owner": owner, "linux_user": linux_user, "title": group["name"], "commands": group["commands"]}))


@app.patch("/api/terminal/sessions/{session_id}")
async def terminal_rename(session_id: str, request: Request, payload: dict[str, Any] = Body(...)):
    owner, _ = _require_terminal_account(request.session)
    return JSONResponse(await terminal_client.request("PATCH", f"/sessions/{quote(session_id, safe='')}" + _owner_query(owner), {"title": payload.get("title")}))


@app.delete("/api/terminal/sessions/{session_id}")
async def terminal_delete(session_id: str, request: Request):
    owner, _ = _require_terminal_account(request.session)
    return JSONResponse(await terminal_client.request("DELETE", f"/sessions/{quote(session_id, safe='')}" + _owner_query(owner)))


@app.websocket("/api/terminal/sessions/{session_id}/ws")
async def terminal_socket(websocket: WebSocket, session_id: str):
    account = terminal_account(current_username(websocket.session))
    if not account or not _websocket_origin_allowed(websocket):
        await websocket.close(code=4403)
        return
    await terminal_client.attach(websocket, session_id, account[0])


# ---------- 终端账号的只读文件接口（文档查看与文件浏览） ----------
# 仅限终端账号；读取经 sudo 以绑定的 Linux 用户身份执行，范围限定在其家目录内。

def _require_file_account(session: dict[str, Any]) -> str:
    account = terminal_account(current_username(session))
    if not account or not account[1]:
        raise HTTPException(status_code=403, detail="仅终端账号可用")
    return account[1]


@app.get("/api/my-files/settings")
async def my_files_settings(request: Request):
    linux_user = _require_file_account(request.session)
    return JSONResponse(await run_in_threadpool(user_files.settings_payload, linux_user))


@app.get("/api/my-files/connections")
async def my_files_connections(request: Request):
    _require_file_account(request.session)
    return JSONResponse({"connections": [{"id": "local", "name": "本机", "type": "local"}]})


@app.get("/api/my-files/common-directories")
async def my_files_common_directories(request: Request):
    _require_file_account(request.session)
    return JSONResponse({"directories": []})


@app.get("/api/my-files/directory")
async def my_files_directory(request: Request, root: int = Query(0, ge=0, le=0), path: str = Query("", max_length=4_096)):
    linux_user = _require_file_account(request.session)
    return JSONResponse(await run_in_threadpool(user_files.list_directory, linux_user, path))


@app.get("/api/my-files/markdown")
async def my_files_markdown(request: Request, root: int = Query(0, ge=0, le=0), path: str = Query(..., min_length=1, max_length=4_096)):
    linux_user = _require_file_account(request.session)
    return JSONResponse(await run_in_threadpool(user_files.read_markdown, linux_user, path))


@app.get("/api/my-files/resource")
async def my_files_resource(request: Request, root: int = Query(0, ge=0, le=0), path: str = Query(..., min_length=1, max_length=4_096)):
    linux_user = _require_file_account(request.session)
    return await run_in_threadpool(user_files.resource_response, linux_user, path, False)


@app.get("/api/my-files/download")
async def my_files_download(request: Request, root: int = Query(0, ge=0, le=0), path: str = Query(..., min_length=1, max_length=4_096)):
    linux_user = _require_file_account(request.session)
    return await run_in_threadpool(user_files.resource_response, linux_user, path, True)


async def _broadcast_terminal_notice(payload: dict[str, Any]) -> int:
    admins = {
        owner
        for socket in _notification_connections
        if (owner := current_username(socket.session)) and is_terminal_admin(owner)
    }
    if not admins:
        return 0
    sent = await _send_online_notice(payload, include=admins)
    return len(sent)


async def _resolve_terminal_title(session_id: str) -> str | None:
    try:
        data = await terminal_client.request("GET", "/sessions")
        for item in data.get("sessions") or []:
            if isinstance(item, dict) and item.get("id") == session_id:
                return str(item.get("title") or "") or None
    except Exception:
        return None
    return None


async def _resolve_terminal_activity(session_id: str) -> tuple[bool, float | None]:
    try:
        data = await terminal_client.request("GET", "/sessions")
        for item in data.get("sessions") or []:
            if isinstance(item, dict) and item.get("id") == session_id:
                last_active = item.get("last_active")
                return True, float(last_active) if last_active is not None else None
        return False, None
    except Exception:
        # 后台短暂不可达时保守视为仍存在且未确认操作，避免漏发重要邮件
        return True, None


terminal_notify.notify_hub.configure(
    broadcaster=_broadcast_terminal_notice,
    session_resolver=_resolve_terminal_title,
    session_activity_resolver=_resolve_terminal_activity,
)


@app.get("/api/terminal/notify/settings")
async def terminal_notify_settings_get(request: Request):
    """读取终端任务提醒配置、Agent Mail CLI 状态与最近通知历史。"""
    _require_terminal_admin(request.session)
    config = terminal_notify.load_notify_config()
    email_status = await terminal_notify.check_agently_status(config["agently_cli_path"])
    return JSONResponse({
        "settings": config,
        "email_status": email_status,
        "history": terminal_notify.notify_hub.history()[:15],
    })


@app.put("/api/terminal/notify/settings")
async def terminal_notify_settings_put(request: Request, payload: dict[str, Any] = Body(...)):
    """保存终端任务提醒配置。"""
    _require_terminal_admin(request.session)
    config = terminal_notify.save_notify_config(payload)
    email_status = await terminal_notify.check_agently_status(config["agently_cli_path"])
    return JSONResponse({
        "settings": config,
        "email_status": email_status,
        "history": terminal_notify.notify_hub.history()[:15],
    })


@app.post("/api/terminal/notify/test")
async def terminal_notify_test(request: Request, payload: dict[str, Any] = Body(default_factory=dict)):
    """发送终端任务提醒测试（支持站内、邮件或全部渠道）。"""
    _require_terminal_admin(request.session)
    channel = str(payload.get("channel") or "all").strip().lower()
    if channel not in {"all", "in_app", "email"}:
        raise HTTPException(status_code=400, detail="无效的测试渠道")
    channels = {"in_app", "email"} if channel == "all" else {channel}
    record = await terminal_notify.notify_hub.notify(
        session_id="",
        session_title="测试终端",
        tool="test",
        event="completed",
        summary="这是一条来自 HannisHub 全局设置的终端任务完成测试提醒。",
        source="test",
        force=True,
        channels=channels,
    )
    return JSONResponse({"ok": True, "record": record})


@app.post("/api/terminal/notify/ack")
async def terminal_notify_ack(request: Request, payload: dict[str, Any] = Body(default_factory=dict)):
    """标记指定终端已被用户查看，自动取消其尚未发出的延迟提醒邮件。"""
    _require_terminal_admin(request.session)
    session_id = str(payload.get("session_id") or "").strip()
    cancelled = terminal_notify.notify_hub.mark_viewed(session_id)
    return JSONResponse({"ok": True, "cancelled": cancelled})


@app.post("/api/terminal/notify/hook")
async def terminal_notify_hook(request: Request, payload: dict[str, Any] = Body(default_factory=dict)):
    """接收本机 CLI Hook（Claude Code / Codex / Agy）上报的任务完成或待确认事件。"""
    record = await terminal_notify.notify_hub.notify(
        session_id=str(payload.get("session_id") or ""),
        session_title=str(payload.get("session_title") or ""),
        tool=str(payload.get("tool") or "shell"),
        event=str(payload.get("event") or "completed"),
        summary=str(payload.get("summary") or ""),
        detail=str(payload.get("detail") or ""),
        cwd=str(payload.get("cwd") or ""),
        source="hook",
    )
    return JSONResponse({"ok": True, "id": record["id"], "in_app": record["in_app"], "email": record["email"]})


@app.post("/api/auth/login")
async def login(request: Request):
    """管理员登录，成功后写入签名 Cookie 会话。"""
    body = await request.json()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    client_ip = request.client.host if request.client else ""
    if not is_configured():
        raise HTTPException(status_code=400, detail="请先初始化管理员账号")
    account_key = login_account_key(username[:USERNAME_LIMIT])
    if not is_login_allowed(client_ip) or not is_login_allowed(account_key):
        raise HTTPException(status_code=429, detail="尝试次数过多，请稍后再试")
    if not authenticate(username, password):
        record_login_failure(client_ip)
        record_login_failure(account_key)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    clear_login_failures(client_ip)
    clear_login_failures(account_key)
    desk_browser.browsers.revoke_session(request.session)
    login_session(request.session, username)
    return JSONResponse({"ok": True, "username": username, "role": account_role(username)})


@app.post("/api/auth/setup")
async def setup(request: Request):
    """首次启动时初始化管理员账号。"""
    if is_configured():
        raise HTTPException(status_code=400, detail="管理员已经初始化")
    body = await request.json()
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    try:
        username = validate_username(username)
        validate_password(password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    configure_admin(username, password)
    login_session(request.session, username)
    return JSONResponse({"ok": True, "username": username})


@app.post("/api/auth/logout")
async def logout(request: Request):
    """退出登录并清空会话。"""
    desk_browser.browsers.revoke_session(request.session)
    request.session.clear()
    return JSONResponse({"ok": True})


@app.post("/api/auth/password")
async def update_password(request: Request):
    """当前用户修改自己的密码；成功后刷新本会话，其他设备上的会话失效。"""
    username = current_username(request.session)
    if not username:
        raise HTTPException(status_code=401, detail="未登录或会话已过期")
    body = await request.json()
    current_password = str(body.get("current_password") or "")
    new_password = str(body.get("new_password") or "")
    try:
        change_password(username, current_password, new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    login_session(request.session, username)
    return JSONResponse({"ok": True})


@app.get("/api/users")
async def users_list(request: Request):
    """列出全部用户（不含密码哈希）。"""
    username = current_username(request.session)
    users = [{**user, "is_self": user["username"] == username} for user in list_users()]
    return JSONResponse({"users": users})


@app.post("/api/users")
async def users_create(payload: dict[str, Any] = Body(...)):
    """新增用户；仅管理员可用。"""
    try:
        user = create_user(str(payload.get("username") or ""), str(payload.get("password") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(user)


@app.post("/api/users/{username}/password")
async def users_reset_password(username: str, request: Request, payload: dict[str, Any] = Body(...)):
    """重置指定用户密码，该用户已有会话全部失效；重置自己时保持本会话登录。"""
    try:
        set_user_password(username, str(payload.get("password") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if username == request.session.get("user"):
        login_session(request.session, username)
    return JSONResponse({"ok": True})


async def _close_owner_terminals(owner: str) -> None:
    """结束某账号名下的全部终端会话；后台不可用时只记录，不阻塞账号操作。"""
    try:
        await terminal_client.request("DELETE", "/sessions" + _owner_query(owner))
    except HTTPException as error:
        LOGGER.warning("结束账号 %s 的终端会话失败：%s", owner, error.detail)


@app.put("/api/users/{username}/terminal")
async def users_set_terminal(username: str, payload: dict[str, Any] = Body(...)):
    """绑定或解除账号的终端 Linux 用户（空字符串解除）；仅管理员可用，变更后该账号需重新登录。"""
    linux_user = str(payload.get("linux_user") or "").strip()
    try:
        await run_in_threadpool(set_terminal_linux_user, username, linux_user or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 绑定变更后旧 shell 的身份不再对应，结束该账号的全部终端会话
    await _close_owner_terminals(username)
    return JSONResponse({"ok": True, "username": username, "terminal_linux_user": linux_user or None, "role": account_role(username)})


@app.delete("/api/users/{username}")
async def users_delete(username: str, request: Request):
    """删除用户；不能删除自己或最后一个用户，被删用户的会话立即失效。"""
    browser_profile = desk_browser.profile_id(username)
    try:
        delete_user(username, current_username(request.session) or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    # 账号删除后清理其按账号保存的数据，避免以后同名新账号继承旧记录
    await _close_owner_terminals(username)
    await run_in_threadpool(model_manager_app.purge_asr_user, username)
    await run_in_threadpool(ocr_records.purge_user, username)
    await run_in_threadpool(todos.purge_user, username)
    await run_in_threadpool(prompt_lobby.purge_user, username)
    await run_in_threadpool(terminal_commands.purge_user, username)
    await run_in_threadpool(lobby_desks.purge_user, username)
    await run_in_threadpool(lobby_notes.purge_user, username)
    await run_in_threadpool(feature_requests.purge_user, username)
    await run_in_threadpool(lobby_linkup.purge_user, username)
    await run_in_threadpool(private_chat.purge_user, username)
    if browser_profile is not None:
        try:
            await desk_browser.browsers.purge(browser_profile)
        except (desk_browser.DockerError, TimeoutError) as error:
            desk_browser.LOG.error("清理已删除账号的浏览器失败：%s", error)
    lobby_presence.presence.notify_desks()
    lobby_presence.presence.notify_all("notes")
    return JSONResponse({"ok": True})


# 统一前端页面在挂载的旧子服务之前注册，避免 /server/connections 等路由
# 被 /server 子应用的根挂载抢先匹配。旧页面与 API 继续完整保留。
app.mount("/llama-manager", model_manager_app.app)
app.mount("/server", server_manager_app.app)
app.mount("/prompt", prompt_service_app.app)

# 3DGS PLY 查看器：宿主页面 + GaussianViewer 子仓库的静态资源（需登录，默认仅管理员）
app.include_router(gaussian_viewer.router)
app.include_router(html_relay.router)
app.mount(gaussian_viewer.MEDIA_MOUNT, gaussian_viewer.media_app(), name="gaussian-viewer-media")

# 静态文件挂载必须在全部 API 与子服务之后，防止根路径覆盖业务路由。
if FRONTEND_OUT_DIR.is_dir():
    app.mount("/_next/static", FrontendStaticFiles(
        FRONTEND_OUT_DIR / "_next" / "static", ROOT_DIR / "frontend" / ".static-cache",
    ), name="frontend-static")
    app.mount("/", StaticFiles(directory=FRONTEND_OUT_DIR, html=True), name="frontend")
