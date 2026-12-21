"""把管理员远程桌面页面、资源与画面流转发给本机独立的 Webtop (Selkies) 容器。"""

from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import RedirectResponse, StreamingResponse

from core.auth import get_settings_section
from server import remote_browser

PREFIX = "/desktop/session/"
PREFIX_NO_SLASH = "/desktop/session"
DEFAULT_PORT = 18084

REQUEST_HEADERS = {
    "accept",
    "accept-encoding",
    "accept-language",
    "content-length",
    "content-type",
    "range",
    "x-requested-with",
}
RESPONSE_HEADERS = {
    "accept-ranges",
    "content-disposition",
    "content-encoding",
    "content-length",
    "content-range",
    "content-security-policy",
    "content-type",
    "cross-origin-embedder-policy",
    "cross-origin-opener-policy",
    "cross-origin-resource-policy",
    "etag",
    "last-modified",
    "permissions-policy",
    "vary",
    "x-content-type-options",
    "x-frame-options",
}


def _config() -> tuple[int, bool]:
    settings = get_settings_section("remote_desktop")
    port = settings.get("backend_port", DEFAULT_PORT) if isinstance(settings, dict) else DEFAULT_PORT
    if type(port) is not int or not 1 <= port <= 65535:
        raise HTTPException(503, "远程桌面后台端口配置无效")
    strip_prefix = settings.get("strip_prefix", True) if isinstance(settings, dict) else True
    if not isinstance(strip_prefix, bool):
        strip_prefix = True
    return port, strip_prefix


def _upstream(connection: Request | WebSocket, scheme: str) -> str:
    port, strip_prefix = _config()
    path = connection.scope["path"]
    if not path.startswith(PREFIX) or "\\" in path or any(part in {".", ".."} for part in path.split("/")):
        raise HTTPException(404, "远程桌面资源路径无效")

    upstream_path = "/" + path[len(PREFIX):] if strip_prefix else path
    query = connection.scope["query_string"].decode("ascii", errors="replace")
    return f"{scheme}://127.0.0.1:{port}{quote(upstream_path)}" + (f"?{query}" if query else "")


def redirect_to_slash(request: Request) -> RedirectResponse:
    query = request.scope["query_string"].decode("ascii", errors="replace")
    target = PREFIX + (f"?{query}" if query else "")
    return RedirectResponse(url=target, status_code=307)


async def resource(request: Request) -> StreamingResponse:
    url = _upstream(request, "http")
    _, strip_prefix = _config()
    headers = {name: value for name, value in request.headers.items() if name.lower() in REQUEST_HEADERS}
    body_stream = request.stream() if request.method not in {"GET", "HEAD", "OPTIONS"} else None

    client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=3), trust_env=False)
    try:
        upstream_req = client.build_request(request.method, url, headers=headers, content=body_stream)
        upstream = await client.send(upstream_req, stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        raise HTTPException(503, "远程桌面暂不可用，请确认桌面容器已启动后刷新") from error
    except BaseException:
        await client.aclose()
        raise

    result_headers = {name: value for name, value in upstream.headers.items() if name.lower() in RESPONSE_HEADERS}
    result_headers["cache-control"] = "no-store"
    result_headers["cross-origin-resource-policy"] = "same-origin"
    result_headers["x-content-type-options"] = "nosniff"
    result_headers["x-frame-options"] = "SAMEORIGIN"

    location = upstream.headers.get("location")
    if location and upstream.is_redirect:
        target = urlsplit(urljoin(url, location))
        if target.netloc != urlsplit(url).netloc:
            await upstream.aclose()
            await client.aclose()
            raise HTTPException(502, "远程桌面返回了无效跳转")
        target_path = target.path or "/"
        if strip_prefix:
            rewritten_path = PREFIX + target_path.lstrip("/")
        else:
            if not target_path.startswith(PREFIX):
                await upstream.aclose()
                await client.aclose()
                raise HTTPException(502, "远程桌面返回了无效跳转")
            rewritten_path = target_path
        result_headers["location"] = target._replace(scheme="", netloc="", path=rewritten_path).geturl()

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=result_headers)


async def stream(websocket: WebSocket) -> None:
    try:
        backend = (_upstream(websocket, "ws"), {})
    except HTTPException:
        await websocket.close(code=4404)
        return
    await remote_browser.stream(websocket, backend)
