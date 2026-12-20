"""独立 PTY 服务：只接收经过服务密钥认证的本机内部请求。"""
import asyncio
import hmac
from contextlib import asynccontextmanager, suppress

from fastapi import Body, FastAPI, HTTPException, Query, WebSocket

from server import terminal_manager
from server.terminal_backend import connection, settings_path

terminal_manager.SETTINGS_PATH = settings_path()


@asynccontextmanager
async def lifespan(app: FastAPI):
    connection()  # 配置缺失时拒绝启动
    reaper = asyncio.create_task(terminal_manager.manager.reaper_loop())
    try:
        yield
    finally:
        reaper.cancel()
        with suppress(asyncio.CancelledError):
            await reaper
        await terminal_manager.manager.shutdown_all()


app = FastAPI(title="HannisHub 独立终端后台", lifespan=lifespan)


class InternalAuth:
    """内部接口也必须认证，避免本机其他网页利用后台执行命令。"""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            headers = dict(scope.get("headers", []))
            expected = f"Bearer {connection()[1]}".encode()
            if not hmac.compare_digest(headers.get(b"authorization", b""), expected):
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 4403})
                else:
                    from fastapi.responses import JSONResponse
                    await JSONResponse({"detail": "内部认证失败"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(InternalAuth)


@app.get("/internal/health")
async def health():
    return {"ok": True}


def _owner(value: str | None) -> str | None:
    """owner 为空字符串视为缺失；会话操作由 Hub 始终携带归属账号。"""
    return value or None


def _linux_user(payload: dict) -> str | None:
    value = payload.get("linux_user")
    if value is not None and not isinstance(value, str):
        raise HTTPException(422, "linux_user 必须是字符串")
    return value or None


@app.get("/internal/sessions")
async def sessions(owner: str | None = Query(None)):
    return {"sessions": terminal_manager.manager.list(_owner(owner)), "idle_timeout_seconds": int(terminal_manager.idle_timeout_seconds())}


@app.post("/internal/sessions")
async def create(payload: dict = Body(...)):
    return {"session": terminal_manager.manager.create(payload["owner"], payload.get("title"), _linux_user(payload))}


@app.post("/internal/run")
async def run(payload: dict = Body(...)):
    return {"session": terminal_manager.manager.run(payload["owner"], payload["title"], payload["commands"], _linux_user(payload))}


@app.patch("/internal/sessions/{session_id}")
async def rename(session_id: str, payload: dict = Body(...), owner: str | None = Query(None)):
    return {"session": terminal_manager.manager.rename(session_id, payload.get("title"), _owner(owner))}


@app.delete("/internal/sessions")
async def close_owner(owner: str = Query(..., min_length=1)):
    return {"closed": await terminal_manager.manager.close_owner(owner)}


@app.delete("/internal/sessions/{session_id}")
async def close(session_id: str, owner: str | None = Query(None)):
    if not await terminal_manager.manager.close(session_id, reason="closed", owner=_owner(owner)):
        raise HTTPException(404, "终端不存在或已释放")
    return {"ok": True}


@app.websocket("/internal/sessions/{session_id}/ws")
async def attach(websocket: WebSocket, session_id: str, owner: str | None = Query(None)):
    session = terminal_manager.manager.sessions.get(session_id)
    if not session or (owner and session.owner != owner):
        await websocket.accept()
        await websocket.close(code=4404)
        return
    await terminal_manager.manager.attach(session_id, websocket, _owner(owner))


if __name__ == "__main__":
    import uvicorn
    from urllib.parse import urlsplit
    uvicorn.run("server.terminal_service:app", host="127.0.0.1", port=urlsplit(connection()[0]).port)
