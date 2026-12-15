"""把管理员页面、接口与 WebSocket 流转发给本机及已配置的远端 T3 Code 服务。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import httpx
from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import Response, StreamingResponse
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from core.auth import get_settings_section

LOG = logging.getLogger("hannishub.t3code_proxy")

PREFIX = "/t3code/proxy/"
PREFIX_NO_SLASH = "/t3code/proxy"
REMOTE_PREFIX = "/t3code/remote/"
DEFAULT_PORT = 3773
TOKEN_TTL_SECONDS = 29 * 24 * 3600
TARGET_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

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
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "x-frame-options",
}


@dataclass(frozen=True)
class ProxyTarget:
    key: str
    port: int
    prefix_no_slash: str
    ssh_host: str = ""
    base_dir: str = ""
    remote_cli: str = "/home/han.li/.local/bin/t3"

    @property
    def prefix(self) -> str:
        return self.prefix_no_slash + "/"


_token_locks: dict[str, asyncio.Lock] = {}
_cached_tokens: dict[str, tuple[str, float]] = {}

_HTML_SHIM_TEMPLATE = """<script data-hannishub-t3code-shim="1">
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

  // 将页面路径归一化到根路径，让 T3 Code 原生前端路由正常工作
  if (window.location.pathname === P || window.location.pathname.startsWith(P + "/")) {
    const stripped = window.location.pathname.slice(P.length) || "/";
    window.history.replaceState(window.history.state, "", stripped + window.location.search + window.location.hash);
  }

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

  const ASSET_PREFIXES = [
    "/assets/",
    "/api/",
    "/attachments/",
    "/favicon",
    "/apple-touch-icon",
    "/icon-",
    "/manifest.webmanifest",
    "/epub-preview.html",
    "/third-party-licenses.json",
  ];
  const shouldRewriteDomUrl = (val) => {
    if (typeof val !== "string") return false;
    let pathname = val;
    if (/^https?:\\/\\//i.test(val)) {
      try {
        const u = new URL(val);
        if (u.origin !== window.location.origin) return false;
        pathname = u.pathname;
      } catch {
        return false;
      }
    }
    if (!pathname.startsWith("/") || pathname.startsWith("//") || pathname.startsWith(P + "/")) return false;
    return ASSET_PREFIXES.some((pre) => pathname.startsWith(pre));
  };
  const rewriteDomUrl = (val) => (shouldRewriteDomUrl(val) ? rewriteUrl(val) : val);

  const origSetAttr = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function(name, value) {
    const lower = String(name).toLowerCase();
    if ((lower === "src" || lower === "href") && typeof value === "string") {
      value = rewriteDomUrl(value);
    }
    return origSetAttr.call(this, name, value);
  };

  for (const [Ctor, prop] of [
    [HTMLLinkElement, "href"],
    [HTMLScriptElement, "src"],
    [HTMLImageElement, "src"],
    [HTMLMediaElement, "src"],
    [HTMLSourceElement, "src"],
    [HTMLIFrameElement, "src"],
  ]) {
    const desc = Object.getOwnPropertyDescriptor(Ctor.prototype, prop);
    if (desc && desc.set && desc.get) {
      Object.defineProperty(Ctor.prototype, prop, {
        configurable: true,
        enumerable: desc.enumerable,
        get() {
          return desc.get.call(this);
        },
        set(v) {
          return desc.set.call(this, rewriteDomUrl(v));
        },
      });
    }
  }
})();
</script>"""


def _local_target() -> ProxyTarget:
    settings = get_settings_section("t3code")
    port = settings.get("backend_port", DEFAULT_PORT) if isinstance(settings, dict) else DEFAULT_PORT
    if type(port) is not int or not 1 <= port <= 65535:
        raise HTTPException(503, "T3 Code 后台端口配置无效")
    return ProxyTarget(key="local", port=port, prefix_no_slash=PREFIX_NO_SLASH)


def list_targets() -> list[dict[str, str]]:
    """返回本机及已配置的远端 T3 Code 代理目标列表，供前端切换栏展示。"""
    items: list[dict[str, str]] = [
        {"id": "local", "label": "本机", "url": PREFIX},
    ]
    settings = get_settings_section("t3code")
    remotes = settings.get("remotes") if isinstance(settings, dict) else None
    if isinstance(remotes, dict):
        for name, entry in remotes.items():
            if not isinstance(name, str) or not TARGET_NAME_RE.match(name) or not isinstance(entry, dict):
                continue
            port = entry.get("port")
            if type(port) is not int or not 1 <= port <= 65535:
                continue
            label = entry.get("label") if isinstance(entry.get("label"), str) and entry.get("label").strip() else (
                entry.get("ssh_host") if isinstance(entry.get("ssh_host"), str) and entry.get("ssh_host").strip() else name
            )
            items.append({
                "id": name,
                "label": label.strip(),
                "url": f"{REMOTE_PREFIX}{name}/",
            })
    return items


def resolve_remote_target(name: str) -> ProxyTarget:
    if not TARGET_NAME_RE.match(name):
        raise HTTPException(404, "T3 Code 远端目标不存在")
    settings = get_settings_section("t3code")
    remotes = settings.get("remotes") if isinstance(settings, dict) else None
    entry = remotes.get(name) if isinstance(remotes, dict) else None
    if not isinstance(entry, dict):
        raise HTTPException(404, "T3 Code 远端目标未配置")
    port = entry.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise HTTPException(503, "T3 Code 远端端口配置无效")
    ssh_host = entry.get("ssh_host", "") if isinstance(entry.get("ssh_host"), str) else ""
    base_dir = entry.get("base_dir", "") if isinstance(entry.get("base_dir"), str) else ""
    remote_cli = entry.get("cli_path", "") if isinstance(entry.get("cli_path"), str) else ""
    return ProxyTarget(
        key=f"remote:{name}",
        port=port,
        prefix_no_slash=f"{REMOTE_PREFIX}{name}",
        ssh_host=ssh_host.strip(),
        base_dir=base_dir.strip(),
        remote_cli=remote_cli.strip() or "/home/han.li/.local/bin/t3",
    )


def _resolve_t3_cli() -> str | None:
    settings = get_settings_section("t3code")
    configured = settings.get("cli_path", "") if isinstance(settings, dict) else ""
    if isinstance(configured, str) and configured.strip():
        candidate = Path(configured.strip()).expanduser()
        if candidate.is_file():
            return str(candidate)
    local_bin = Path.home() / ".local" / "bin" / "t3"
    if local_bin.is_file():
        return str(local_bin)
    return shutil.which("t3")


async def _get_bearer_token(target: ProxyTarget | None = None, *, force_refresh: bool = False) -> str | None:
    """按目标签发并缓存 T3 Code 访问令牌，避免每次打开页面重复配对。"""
    resolved = target or _local_target()
    now = time.monotonic()
    cached = _cached_tokens.get(resolved.key)
    if not force_refresh and cached and now < cached[1]:
        return cached[0]

    lock = _token_locks.setdefault(resolved.key, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _cached_tokens.get(resolved.key)
        if not force_refresh and cached and now < cached[1]:
            return cached[0]

        if resolved.ssh_host:
            cmd = [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=8",
                resolved.ssh_host,
                resolved.remote_cli,
                "auth",
                "session",
                "issue",
                "--label",
                "hannishub-proxy",
                "--ttl",
                "30d",
                "--token-only",
            ]
            if resolved.base_dir:
                cmd.extend(["--base-dir", resolved.base_dir])
        else:
            cli = _resolve_t3_cli()
            if not cli:
                LOG.warning("未找到 t3 命令，无法自动签发 T3 Code 会话令牌")
                return None
            cmd = [
                cli,
                "auth",
                "session",
                "issue",
                "--label",
                "hannishub-proxy",
                "--ttl",
                "30d",
                "--token-only",
            ]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
        except (OSError, TimeoutError) as error:
            LOG.warning("签发 T3 Code 会话令牌失败（%s）：%s", resolved.key, error)
            return None

        if proc.returncode != 0:
            LOG.warning(
                "签发 T3 Code 会话令牌失败（%s，退出码 %s）：%s",
                resolved.key,
                proc.returncode,
                stderr.decode("utf-8", errors="replace").strip(),
            )
            return None

        token = stdout.decode("utf-8", errors="replace").strip()
        if not token:
            return None
        _cached_tokens[resolved.key] = (token, time.monotonic() + TOKEN_TTL_SECONDS)
        return token


def _upstream_url(connection: Request | WebSocket, scheme: str, target: ProxyTarget | None = None) -> str:
    resolved = target or _local_target()
    path = connection.scope["path"]
    if path == resolved.prefix_no_slash:
        subpath = "/"
    elif path.startswith(resolved.prefix):
        subpath = "/" + path[len(resolved.prefix):]
    else:
        raise HTTPException(404, "T3 Code 资源路径无效")
    if "\\" in subpath or any(part in {".", ".."} for part in subpath.split("/")):
        raise HTTPException(404, "T3 Code 资源路径无效")
    query = connection.scope["query_string"].decode("ascii", errors="replace")
    return f"{scheme}://127.0.0.1:{resolved.port}{quote(subpath, safe='/:@!$&\'()*+,;=')}" + (f"?{query}" if query else "")


def _rewrite_html(html: str, prefix_no_slash: str = PREFIX_NO_SLASH) -> str:
    escaped = re.escape(prefix_no_slash.lstrip("/"))
    attr_re = re.compile(rf"""(\b(?:src|href)\s*=\s*["'])(/(?!/|{escaped}(?:/|$)))""", re.IGNORECASE)
    rewritten = attr_re.sub(rf"\1{prefix_no_slash}\2", html)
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
        if target.netloc == upstream_parsed.netloc:
            next_path = target.path if target.path.startswith(prefix) else f"{prefix_no_slash}{target.path or '/'}"
            headers["location"] = target._replace(scheme="", netloc="", path=next_path).geturl()
    return headers


async def resource(request: Request, target: ProxyTarget | None = None) -> Response:
    resolved = target or _local_target()
    url = _upstream_url(request, "http", resolved)
    body_bytes = await request.body()

    async def _send(force_refresh: bool = False) -> tuple[httpx.AsyncClient, httpx.Response]:
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in STRIP_REQUEST_HEADERS and not name.lower().startswith("sec-fetch-")
        }
        token = await _get_bearer_token(resolved, force_refresh=force_refresh)
        if token and "authorization" not in {k.lower() for k in headers}:
            headers["authorization"] = f"Bearer {token}"
        client = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5), trust_env=False)
        try:
            req = client.build_request(request.method, url, headers=headers, content=body_bytes if body_bytes else None)
            upstream = await client.send(req, stream=True)
            return client, upstream
        except httpx.HTTPError as error:
            await client.aclose()
            raise HTTPException(503, "T3 Code 服务暂不可用，请确认对应服务与隧道已启动") from error
        except BaseException:
            await client.aclose()
            raise

    client, upstream = await _send(force_refresh=False)
    if upstream.status_code == 401:
        await upstream.aclose()
        await client.aclose()
        client, upstream = await _send(force_refresh=True)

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
        rewritten = (
            _rewrite_html(text, resolved.prefix_no_slash)
            if is_html
            else _rewrite_css(text, resolved.prefix_no_slash)
        )
        headers = _build_response_headers(
            upstream,
            url,
            include_content_encoding=False,
            prefix_no_slash=resolved.prefix_no_slash,
        )
        if is_html:
            headers["cache-control"] = "no-store"
        return Response(
            content=rewritten.encode("utf-8"),
            status_code=upstream.status_code,
            headers=headers,
        )

    headers = _build_response_headers(
        upstream,
        url,
        include_content_encoding=True,
        prefix_no_slash=resolved.prefix_no_slash,
    )

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=headers)


async def stream(websocket: WebSocket, target: ProxyTarget | None = None) -> None:
    try:
        resolved = target or _local_target()
        url = _upstream_url(websocket, "ws", resolved)
    except HTTPException:
        await websocket.close(code=4404)
        return

    token = await _get_bearer_token(resolved, force_refresh=False)
    extra_headers: dict[str, str] = {"Origin": f"http://127.0.0.1:{resolved.port}"}
    if token:
        extra_headers["Authorization"] = f"Bearer {token}"

    tasks: list[asyncio.Task] = []
    accepted = False
    try:
        subprotocols = websocket.scope.get("subprotocols") or None
        async with connect(
            url,
            proxy=None,
            subprotocols=subprotocols,
            additional_headers=extra_headers,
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
