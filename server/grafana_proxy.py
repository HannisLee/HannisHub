"""把内网 Grafana 集群 GPU 监控页面、API 与 WebSocket 反向代理到 Hub 同源路径。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import suppress
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import Response, StreamingResponse
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from core.auth import get_settings_section

LOG = logging.getLogger("hannishub.grafana_proxy")

PREFIX = "/gpu-monitor/proxy/"
PREFIX_NO_SLASH = "/gpu-monitor/proxy"

DEFAULT_UPSTREAM_BASE = "http://frp-cup.com:18013"
DEFAULT_DASHBOARD_PATH = (
    "/d/QGG3e8J4k/gpu-monitor"
    "?orgId=1&refresh=5s&from=now-15m&to=now&timezone=browser&var-instance=$__all&var-Filters="
)

# 不透传给上游的请求头（hop-by-hop、cookie、来源与压缩协商由代理层控制）
STRIP_REQUEST_HEADERS = {
    "accept-encoding",
    "connection",
    "content-length",
    "cookie",
    "host",
    "keep-alive",
    "origin",
    "proxy-authenticate",
    "proxy-authorization",
    "referer",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

# 禁止原样透传给浏览器的响应头
STRIP_RESPONSE_HEADERS = {
    "connection",
    "content-encoding",
    "content-length",
    "content-security-policy",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "set-cookie",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "x-frame-options",
}

_HTML_SHIM_TEMPLATE = """<script data-hannishub-grafana-shim="1">
(() => {
  const P = __PREFIX_JSON__;
  const prefixPath = (path) => {
    if (!path || typeof path !== "string") return path;
    if (path === P || path.startsWith(P + "/")) return path;
    if (path.startsWith("/") && !path.startsWith("//")) return P + path;
    return path;
  };
  const rewriteUrl = (input) => {
    if (typeof input === "string") {
      if (input.startsWith("/") && !input.startsWith("//")) return prefixPath(input);
      try {
        const u = new URL(input);
        if (u.origin === window.location.origin) {
          u.pathname = prefixPath(u.pathname);
          return u.toString();
        }
      } catch {}
      return input;
    }
    if (input instanceof URL) {
      if (input.origin === window.location.origin) {
        const copy = new URL(input.toString());
        copy.pathname = prefixPath(copy.pathname);
        return copy;
      }
      return input;
    }
    return input;
  };
  const rewriteWsUrl = (input) => {
    try {
      const u = new URL(String(input), window.location.href);
      if ((u.protocol === "ws:" || u.protocol === "wss:") && u.host === window.location.host) {
        u.pathname = prefixPath(u.pathname);
        return u.toString();
      }
    } catch {}
    return input;
  };

  // 在 Grafana 写入 bootData 时自动同步子路径与当前站点地址
  let bootDataValue;
  try {
    Object.defineProperty(window, "grafanaBootData", {
      configurable: true,
      enumerable: true,
      get() {
        return bootDataValue;
      },
      set(val) {
        if (val && typeof val === "object" && val.settings && typeof val.settings === "object") {
          val.settings.appSubUrl = P;
          val.settings.appUrl = window.location.origin + P + "/";
        }
        bootDataValue = val;
      },
    });
  } catch {}

  const origFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    if (input instanceof Request) {
      const rewritten = rewriteUrl(input.url);
      if (rewritten !== input.url) {
        return origFetch(new Request(rewritten, input), init);
      }
      return origFetch(input, init);
    }
    return origFetch(rewriteUrl(input), init);
  };

  const OrigWS = window.WebSocket;
  window.WebSocket = function(url, protocols) {
    const nextUrl = rewriteWsUrl(url);
    return protocols !== undefined ? new OrigWS(nextUrl, protocols) : new OrigWS(nextUrl);
  };
  window.WebSocket.prototype = OrigWS.prototype;
  Object.setPrototypeOf(window.WebSocket, OrigWS);

  if (window.EventSource) {
    const OrigES = window.EventSource;
    window.EventSource = function(url, init) {
      return new OrigES(rewriteUrl(url), init);
    };
    window.EventSource.prototype = OrigES.prototype;
    Object.setPrototypeOf(window.EventSource, OrigES);
  }

  const origXhrOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    return origXhrOpen.call(this, method, rewriteUrl(url), ...rest);
  };
})();
</script>"""

_BASE_TAG_RE = re.compile(r"""<base\b[^>]*\bhref\s*=\s*["'][^"']*["'][^>]*>""", re.IGNORECASE)
_CROSSORIGIN_ANON_RE = re.compile(r"""\s+crossorigin\s*=\s*["']anonymous["']""", re.IGNORECASE)
_APP_SUB_URL_RE = re.compile(r'"appSubUrl"\s*:\s*"[^"]*"')


def get_upstream_base() -> str:
    """读取上游 Grafana 基地址，未配置时使用默认内网地址。"""
    settings = get_settings_section("grafana")
    raw = settings.get("upstream_base_url", "") if isinstance(settings, dict) else ""
    base = raw.strip().rstrip("/") if isinstance(raw, str) and raw.strip() else DEFAULT_UPSTREAM_BASE
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(503, "Grafana 上游地址配置无效")
    return base


def get_default_dashboard_path() -> str:
    """读取默认打开的 Grafana 看板路径（含查询参数）。"""
    settings = get_settings_section("grafana")
    raw = settings.get("default_path", "") if isinstance(settings, dict) else ""
    path = raw.strip() if isinstance(raw, str) and raw.strip() else DEFAULT_DASHBOARD_PATH
    if not path.startswith("/") or path.startswith("//"):
        return DEFAULT_DASHBOARD_PATH
    return path


def get_embed_url() -> str:
    """返回前端 iframe 使用的同源代理看板地址。"""
    return f"{PREFIX_NO_SLASH}{get_default_dashboard_path()}"


def _upstream_url(connection: Request | WebSocket, *, websocket: bool = False) -> tuple[str, str]:
    """将浏览器请求的代理路径映射为上游 Grafana URL，同时返回上游 Origin。"""
    base = get_upstream_base()
    parsed_base = urlsplit(base)
    origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
    scheme = ("wss" if parsed_base.scheme == "https" else "ws") if websocket else parsed_base.scheme

    path = connection.scope["path"]
    if path == PREFIX_NO_SLASH:
        subpath = "/"
    elif path.startswith(PREFIX):
        subpath = "/" + path[len(PREFIX):]
    else:
        raise HTTPException(404, "Grafana 资源路径无效")
    if "\\" in subpath or any(part in {".", ".."} for part in subpath.split("/")):
        raise HTTPException(404, "Grafana 资源路径无效")

    base_path = parsed_base.path.rstrip("/")
    full_path = f"{base_path}{subpath}" if base_path else subpath
    query = connection.scope["query_string"].decode("ascii", errors="replace")
    url = f"{scheme}://{parsed_base.netloc}{quote(full_path, safe='/:@!$&\'()*+,;=')}" + (f"?{query}" if query else "")
    return url, origin


def _rewrite_html(html: str, prefix_no_slash: str = PREFIX_NO_SLASH) -> str:
    prefix = prefix_no_slash + "/"
    # 1. 重写 <base href> 为代理前缀，使 Grafana 的相对静态资源（public/build/...）正确解析
    rewritten = _BASE_TAG_RE.sub(f'<base href="{prefix}" />', html, count=1)
    # 2. 移除 crossorigin="anonymous"，确保同源 ES Module 脚本携带 Hub 登录态 Cookie
    rewritten = _CROSSORIGIN_ANON_RE.sub("", rewritten)
    # 3. 改写内联配置中的 appSubUrl
    rewritten = _APP_SUB_URL_RE.sub(f'"appSubUrl":{json.dumps(prefix_no_slash)}', rewritten)
    # 4. 改写 HTML 属性中的根相对路径
    escaped = re.escape(prefix_no_slash.lstrip("/"))
    attr_re = re.compile(rf"""(\b(?:src|href)\s*=\s*["'])(/(?!/|{escaped}(?:/|$)))""", re.IGNORECASE)
    rewritten = attr_re.sub(rf"\1{prefix_no_slash}\2", rewritten)
    # 5. 在 <head> 最前注入运行时请求前缀与 bootData 垫片
    shim = _HTML_SHIM_TEMPLATE.replace("__PREFIX_JSON__", json.dumps(prefix_no_slash))
    head_match = re.search(r"<head\b[^>]*>", rewritten, flags=re.IGNORECASE)
    if head_match:
        insert_at = head_match.end()
        return rewritten[:insert_at] + "\n" + shim + rewritten[insert_at:]
    return shim + "\n" + rewritten


def _rewrite_css(css: str, prefix_no_slash: str = PREFIX_NO_SLASH) -> str:
    escaped = re.escape(prefix_no_slash.lstrip("/"))
    css_re = re.compile(rf"""(url\(\s*["']?)(/(?!/|{escaped}(?:/|$)))""", re.IGNORECASE)
    return css_re.sub(rf"\1{prefix_no_slash}\2", css)


def _build_response_headers(
    upstream: httpx.Response,
    upstream_url: str,
    *,
    include_content_encoding: bool,
    prefix_no_slash: str = PREFIX_NO_SLASH,
) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in upstream.headers.items():
        lower = name.lower()
        if lower in STRIP_RESPONSE_HEADERS:
            if include_content_encoding and lower in {"content-encoding", "content-length"}:
                headers[lower] = value
            continue
        headers[lower] = value

    headers["x-frame-options"] = "SAMEORIGIN"
    headers["content-security-policy"] = "frame-ancestors 'self'"
    headers["x-content-type-options"] = "nosniff"
    headers.setdefault("cross-origin-resource-policy", "same-origin")

    prefix = prefix_no_slash + "/"
    location = upstream.headers.get("location")
    if location and upstream.is_redirect:
        target = urlsplit(urljoin(upstream_url, location))
        upstream_parsed = urlsplit(upstream_url)
        # 兼容 Grafana 内部配置的 localhost:3000 或上游同源重定向
        if target.netloc == upstream_parsed.netloc or target.hostname in {"localhost", "127.0.0.1"}:
            next_path = target.path if target.path.startswith(prefix) else f"{prefix_no_slash}{target.path or '/'}"
            headers["location"] = target._replace(scheme="", netloc="", path=next_path).geturl()
    return headers


async def resource(request: Request) -> Response:
    """代理 Grafana HTTP 请求（页面、静态资源、数据源查询 API）。"""
    url, _ = _upstream_url(request, websocket=False)
    body_bytes = await request.body()

    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() not in STRIP_REQUEST_HEADERS and not name.lower().startswith("sec-fetch-")
    }

    client = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=8), trust_env=False)
    try:
        req = client.build_request(request.method, url, headers=headers, content=body_bytes if body_bytes else None)
        upstream = await client.send(req, stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        LOG.warning("访问内网 Grafana 失败（%s）：%s", url, error)
        raise HTTPException(503, "内网 GPU 监控（Grafana）暂不可达，请确认内网服务与穿透连接正常") from error
    except BaseException:
        await client.aclose()
        raise

    content_type = (upstream.headers.get("content-type") or "").lower()
    is_html = content_type.startswith("text/html")
    is_css = content_type.startswith("text/css")

    if is_html or is_css:
        try:
            raw = await upstream.aread()
        finally:
            await upstream.aclose()
            await client.aclose()
        text = raw.decode("utf-8", errors="replace")
        rewritten = _rewrite_html(text) if is_html else _rewrite_css(text)
        resp_headers = _build_response_headers(upstream, url, include_content_encoding=False)
        if is_html:
            resp_headers["cache-control"] = "no-store"
        return Response(
            content=rewritten.encode("utf-8"),
            status_code=upstream.status_code,
            headers=resp_headers,
        )

    resp_headers = _build_response_headers(upstream, url, include_content_encoding=True)

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=resp_headers)


async def stream(websocket: WebSocket) -> None:
    """代理 Grafana Live WebSocket 连接。"""
    try:
        url, origin = _upstream_url(websocket, websocket=True)
    except HTTPException:
        await websocket.close(code=4404)
        return

    tasks: list[asyncio.Task] = []
    accepted = False
    try:
        subprotocols = websocket.scope.get("subprotocols") or None
        async with connect(
            url,
            proxy=None,
            subprotocols=subprotocols,
            additional_headers={"Origin": origin},
            max_size=16 * 1024 * 1024,
        ) as upstream:
            await websocket.accept(subprotocol=upstream.subprotocol)
            accepted = True

            async def to_backend():
                while True:
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
                    if message.get("bytes") is not None:
                        await upstream.send(message["bytes"])
                    elif message.get("text") is not None:
                        await upstream.send(message["text"])

            async def to_browser():
                while True:
                    message = await upstream.recv()
                    if isinstance(message, bytes):
                        await websocket.send_bytes(message)
                    else:
                        await websocket.send_text(message)

            tasks = [asyncio.create_task(to_backend()), asyncio.create_task(to_browser())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
    except ConnectionClosed as error:
        with suppress(RuntimeError, OSError):
            await websocket.close(code=1000 if error.rcvd and error.rcvd.code == 1000 else 1013)
    except (WebSocketException, OSError, TimeoutError, RuntimeError):
        with suppress(RuntimeError, OSError):
            if not accepted:
                await websocket.accept()
            await websocket.close(code=1013)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
