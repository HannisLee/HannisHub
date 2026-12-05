"""LLM API 中转站：校验外部中转密钥后，将请求透明转发至内网 LLM API（支持 SSE 流式响应）。"""

from __future__ import annotations

import hmac
import secrets
import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from core.auth import get_settings_section, update_settings_section

SETTINGS_SECTION = "llm_relay"
DEFAULT_TIMEOUT_SECONDS = 300
MIN_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 1800
DEFAULT_IDLE_STOP_MINUTES = 120
MAX_IDLE_STOP_MINUTES = 1440

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
    "cookie",
    "origin",
    "referer",
})

_AUTH_HEADER_NAMES = frozenset({
    "authorization",
    "x-api-key",
    "x-goog-api-key",
})

_RESPONSE_SKIP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
})

_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PUT, PATCH, DELETE, OPTIONS, HEAD",
    "Access-Control-Allow-Headers": "*",
    "Access-Control-Max-Age": "600",
}


def generate_relay_api_key() -> str:
    """生成高熵随机中转密钥（sk-hub- 前缀）。"""
    return f"sk-hub-{secrets.token_urlsafe(24)}"


def _default_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "upstream_base_url": "",
        "upstream_api_key": "",
        "relay_api_key": generate_relay_api_key(),
        "public_base_url": "",
        "timeout_seconds": DEFAULT_TIMEOUT_SECONDS,
        "idle_stop_minutes": DEFAULT_IDLE_STOP_MINUTES,
    }


def _validate_http_url(url: str, field_label: str) -> str:
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        return ""
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_label}不能包含空白字符")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field_label}必须以 http:// 或 https:// 开头并包含有效主机地址")
    return cleaned


def normalize_config(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    """清洗并校验中转站配置。"""
    base = dict(fallback) if fallback else _default_config()
    if not isinstance(raw, dict):
        return base

    enabled = bool(raw.get("enabled", base["enabled"]))
    upstream_base_url = _validate_http_url(
        str(raw.get("upstream_base_url", base.get("upstream_base_url", ""))),
        "内网 LLM API 地址",
    )
    public_base_url = _validate_http_url(
        str(raw.get("public_base_url", base.get("public_base_url", ""))),
        "外网基础地址",
    )
    upstream_api_key = str(raw.get("upstream_api_key", base.get("upstream_api_key", ""))).strip()
    relay_api_key = str(raw.get("relay_api_key", base.get("relay_api_key", ""))).strip()

    if len(relay_api_key) < 8 or any(ch.isspace() for ch in relay_api_key):
        raise ValueError("中转 API Key 至少需要 8 个字符，且不能包含空白字符")

    try:
        timeout_seconds = int(raw.get("timeout_seconds", base.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)))
    except (TypeError, ValueError) as exc:
        raise ValueError("请求超时时间必须为整数") from exc
    if timeout_seconds < MIN_TIMEOUT_SECONDS or timeout_seconds > MAX_TIMEOUT_SECONDS:
        raise ValueError(f"请求超时时间需在 {MIN_TIMEOUT_SECONDS} 到 {MAX_TIMEOUT_SECONDS} 秒之间")

    try:
        idle_stop_minutes = int(raw.get("idle_stop_minutes", base.get("idle_stop_minutes", DEFAULT_IDLE_STOP_MINUTES)))
    except (TypeError, ValueError) as exc:
        raise ValueError("空闲自动停止时间必须为整数") from exc
    if idle_stop_minutes < 0 or idle_stop_minutes > MAX_IDLE_STOP_MINUTES:
        raise ValueError(f"空闲自动停止时间需在 0 到 {MAX_IDLE_STOP_MINUTES} 分钟之间（0 表示关闭）")

    if enabled and not upstream_base_url:
        raise ValueError("启用中转站前请先填写内网 LLM API 地址")

    return {
        "enabled": enabled,
        "upstream_base_url": upstream_base_url,
        "upstream_api_key": upstream_api_key,
        "relay_api_key": relay_api_key,
        "public_base_url": public_base_url,
        "timeout_seconds": timeout_seconds,
        "idle_stop_minutes": idle_stop_minutes,
    }


def build_upstream_url(upstream_base_url: str, path: str, query: str = "") -> str:
    """将请求子路径与内网基础地址智能拼接，避免 /v1/v1 重复。"""
    base = upstream_base_url.strip().rstrip("/")
    clean_path = path.lstrip("/")
    if base.endswith("/v1") and (clean_path == "v1" or clean_path.startswith("v1/")):
        clean_path = clean_path[2:].lstrip("/")
    target = f"{base}/{clean_path}" if clean_path else base
    if query:
        target = f"{target}?{query}"
    return target


def webui_upstream_root(upstream_base_url: str) -> str:
    """从内网 LLM API 地址推导服务根地址（去掉末尾 /v1，供代理 llama.cpp WebUI）。"""
    base = upstream_base_url.strip().rstrip("/")
    if base.endswith("/v1"):
        return base[:-3].rstrip("/")
    return base


def extract_client_api_key(headers: Any) -> tuple[str, str]:
    """从请求头中提取客户端传入的 API Key 及其来源头名称。"""
    auth_header = headers.get("authorization") or ""
    if auth_header:
        stripped = auth_header.strip()
        if stripped.lower().startswith("bearer "):
            return stripped[7:].strip(), "authorization"
        return stripped, "authorization"
    x_api_key = (headers.get("x-api-key") or "").strip()
    if x_api_key:
        return x_api_key, "x-api-key"
    x_goog_key = (headers.get("x-goog-api-key") or "").strip()
    if x_goog_key:
        return x_goog_key, "x-goog-api-key"
    return "", ""


def _openai_error(status_code: int, message: str, err_type: str = "relay_error") -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": err_type}},
        status_code=status_code,
        headers={"Cache-Control": "no-store", **_CORS_HEADERS},
    )


class LlmRelayService:
    """管理中转站配置、连接池、转发与连通性测试。"""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self.active_requests = 0
        self.total_requests = 0
        self.failed_requests = 0
        self.auth_failures = 0
        self.last_request_at: str | None = None
        self.last_activity_mono: float = time.monotonic()
        self.last_error: str | None = None

    def touch_activity(self) -> None:
        """刷新最近活动时间（用于空闲自动停止远端模型计时）。"""
        self.last_activity_mono = time.monotonic()

    def idle_seconds(self) -> float:
        """返回自最近一次转发/WebUI/启动活动以来的空闲秒数；有活跃请求时恒为 0。"""
        if self.active_requests > 0:
            return 0.0
        return max(0.0, time.monotonic() - self.last_activity_mono)

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                follow_redirects=False,
                timeout=httpx.Timeout(DEFAULT_TIMEOUT_SECONDS, connect=10.0),
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def load_config(self) -> dict[str, Any]:
        """读取持久化配置；首次读取时自动补齐并保存随机中转密钥。"""
        saved = get_settings_section(SETTINGS_SECTION)
        if not saved:
            cfg = _default_config()
            update_settings_section(SETTINGS_SECTION, cfg)
            return cfg
        try:
            cfg = normalize_config(saved)
        except ValueError:
            cfg = _default_config()
            # 保留尚可用的非空字段，避免轻微损坏丢失地址
            if isinstance(saved, dict):
                try:
                    cfg["upstream_base_url"] = _validate_http_url(str(saved.get("upstream_base_url", "")), "内网 LLM API 地址")
                except ValueError:
                    pass
                cfg["upstream_api_key"] = str(saved.get("upstream_api_key", "")).strip()
            update_settings_section(SETTINGS_SECTION, cfg)
            return cfg
        if saved != cfg:
            update_settings_section(SETTINGS_SECTION, cfg)
        return cfg

    def status_snapshot(self) -> dict[str, Any]:
        cfg = self.load_config()
        return {
            "config": cfg,
            "active_requests": self.active_requests,
            "total_requests": self.total_requests,
            "failed_requests": self.failed_requests,
            "auth_failures": self.auth_failures,
            "last_request_at": self.last_request_at,
            "last_error": self.last_error,
        }

    def apply_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        current = self.load_config()
        merged = dict(current)
        for key, value in patch.items():
            if value is not None:
                merged[key] = value
        cfg = normalize_config(merged, fallback=current)
        update_settings_section(SETTINGS_SECTION, cfg)
        if not cfg["enabled"]:
            self.last_error = None
        return self.status_snapshot()

    def rotate_api_key(self) -> dict[str, Any]:
        return self.apply_config({"relay_api_key": generate_relay_api_key()})

    async def forward(self, request: Request, path: str) -> Response:
        """接收外部请求，校验中转密钥后流式转发给内网 LLM API。"""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_CORS_HEADERS)

        cfg = self.load_config()
        if not cfg["enabled"]:
            return _openai_error(503, "LLM 中转站未启用", "service_unavailable")
        if not cfg["upstream_base_url"]:
            return _openai_error(503, "未配置内网 LLM API 地址", "service_unavailable")

        token, auth_source = extract_client_api_key(request.headers)
        if not token or not hmac.compare_digest(token, cfg["relay_api_key"]):
            self.auth_failures += 1
            return _openai_error(401, "无效的中转 API Key", "authentication_error")

        target_url = build_upstream_url(cfg["upstream_base_url"], path, request.url.query)

        # 构造转发请求头：过滤逐跳头与原中转鉴权头，按需注入内网鉴权头
        forward_headers: list[tuple[str, str]] = []
        for key, value in request.headers.raw:
            lower = key.decode("latin-1").lower()
            if lower in _HOP_BY_HOP_HEADERS or lower in _AUTH_HEADER_NAMES:
                continue
            forward_headers.append((key.decode("latin-1"), value.decode("latin-1")))
        forward_headers.append(("Accept-Encoding", "identity"))

        upstream_key = cfg.get("upstream_api_key") or ""
        if upstream_key:
            if auth_source == "x-api-key":
                forward_headers.append(("x-api-key", upstream_key))
            elif auth_source == "x-goog-api-key":
                forward_headers.append(("x-goog-api-key", upstream_key))
            else:
                forward_headers.append(("Authorization", f"Bearer {upstream_key}"))

        body = await request.body()
        client = self._get_client()
        timeout = httpx.Timeout(float(cfg["timeout_seconds"]), connect=10.0)

        self.active_requests += 1
        self.total_requests += 1
        self.last_request_at = datetime.now(timezone.utc).isoformat()
        self.touch_activity()

        upstream_req = client.build_request(
            method=request.method,
            url=target_url,
            headers=forward_headers,
            content=body if body else None,
            timeout=timeout,
        )

        try:
            upstream_resp = await client.send(upstream_req, stream=True)
        except httpx.TimeoutException as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"内网 API 响应超时：{exc}"
            return _openai_error(504, "内网 LLM API 响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"连接内网 API 失败：{exc}"
            return _openai_error(502, f"连接内网 LLM API 失败：{exc}", "bad_gateway")

        self.last_error = None

        response_headers: dict[str, str] = {}
        for key, value in upstream_resp.headers.items():
            lower = key.lower()
            if lower in _RESPONSE_SKIP_HEADERS:
                continue
            response_headers[key] = value
        response_headers.setdefault("Access-Control-Allow-Origin", "*")

        content_type = upstream_resp.headers.get("content-type", "")
        if "text/event-stream" in content_type.lower():
            response_headers["Cache-Control"] = "no-cache"
            response_headers["X-Accel-Buffering"] = "no"

        async def _stream_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream_resp.aiter_raw():
                    if chunk:
                        yield chunk
            except httpx.HTTPError as exc:
                self.failed_requests += 1
                self.last_error = f"流式读取内网响应中断：{exc}"
            finally:
                await upstream_resp.aclose()
                self.active_requests = max(0, self.active_requests - 1)
                self.touch_activity()

        return StreamingResponse(
            _stream_body(),
            status_code=upstream_resp.status_code,
            headers=response_headers,
            media_type=content_type or None,
        )

    async def forward_webui(self, request: Request, path: str) -> Response:
        """代理管理员访问内网 llama.cpp 自带的 WebUI（含其静态资源与流式对话接口）。"""
        cfg = self.load_config()
        if not cfg["upstream_base_url"]:
            return JSONResponse({"detail": "请先在中转站配置内网 LLM API 地址"}, status_code=503)
        self.touch_activity()

        root = webui_upstream_root(cfg["upstream_base_url"])
        clean_path = path.lstrip("/")
        target_url = f"{root}/{clean_path}" if clean_path else f"{root}/"
        if request.url.query:
            target_url = f"{target_url}?{request.url.query}"

        forward_headers: list[tuple[str, str]] = []
        has_auth = False
        has_accept_encoding = False
        for key, value in request.headers.raw:
            lower = key.decode("latin-1").lower()
            if lower in _HOP_BY_HOP_HEADERS and lower != "accept-encoding":
                continue
            if lower == "authorization":
                has_auth = True
            elif lower == "accept-encoding":
                has_accept_encoding = True
            forward_headers.append((key.decode("latin-1"), value.decode("latin-1")))
        if not has_accept_encoding:
            # llama-server 内置 WebUI 以预压缩 index.html.gz 提供，要求请求头声明支持 gzip
            forward_headers.append(("Accept-Encoding", "gzip"))

        upstream_key = cfg.get("upstream_api_key") or ""
        if upstream_key and not has_auth:
            forward_headers.append(("Authorization", f"Bearer {upstream_key}"))

        body = await request.body()
        client = self._get_client()
        timeout = httpx.Timeout(float(cfg["timeout_seconds"]), connect=10.0)
        upstream_req = client.build_request(
            method=request.method,
            url=target_url,
            headers=forward_headers,
            content=body if body else None,
            timeout=timeout,
        )

        try:
            upstream_resp = await client.send(upstream_req, stream=True)
        except httpx.TimeoutException as exc:
            return JSONResponse({"detail": f"内网 WebUI 响应超时：{exc}"}, status_code=504)
        except httpx.RequestError as exc:
            return JSONResponse({"detail": f"无法连接内网 llama.cpp WebUI：{exc}"}, status_code=502)

        response_headers: dict[str, str] = {}
        for key, value in upstream_resp.headers.items():
            lower = key.lower()
            # 使用 aiter_raw() 透传原始字节，保留 content-encoding 供浏览器原生解压（如 llama.cpp 的 gzip WebUI）
            if (lower in _RESPONSE_SKIP_HEADERS and lower != "content-encoding") or lower == "x-frame-options":
                continue
            if lower == "location" and value.startswith("/"):
                response_headers[key] = f"/relay-webui{value}"
                continue
            response_headers[key] = value

        content_type = upstream_resp.headers.get("content-type", "")
        if "text/event-stream" in content_type.lower():
            response_headers["Cache-Control"] = "no-cache"
            response_headers["X-Accel-Buffering"] = "no"

        async def _stream_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream_resp.aiter_raw():
                    if chunk:
                        yield chunk
            finally:
                await upstream_resp.aclose()

        return StreamingResponse(
            _stream_body(),
            status_code=upstream_resp.status_code,
            headers=response_headers,
            media_type=content_type or None,
        )

    async def test_upstream(
        self,
        *,
        mode: str = "models",
        upstream_base_url: str | None = None,
        upstream_api_key: str | None = None,
        model: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        """测试内网 LLM API 连通性（拉取模型列表或发起一次简短对话）。"""
        cfg = self.load_config()
        raw_base = cfg["upstream_base_url"] if upstream_base_url is None else upstream_base_url
        base_url = _validate_http_url(str(raw_base), "内网 LLM API 地址")
        if not base_url:
            raise ValueError("请先填写内网 LLM API 地址")

        api_key = cfg["upstream_api_key"] if upstream_api_key is None else str(upstream_api_key).strip()
        headers: dict[str, str] = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        test_mode = (mode or "models").strip().lower()
        if test_mode not in {"models", "chat"}:
            raise ValueError("测试模式仅支持 models 或 chat")

        client = self._get_client()
        timeout = httpx.Timeout(30.0, connect=8.0)

        if test_mode == "models":
            target_url = build_upstream_url(base_url, "v1/models")
            started = time.perf_counter()
            try:
                resp = await client.get(target_url, headers=headers, timeout=timeout)
            except httpx.RequestError as exc:
                return {
                    "ok": False,
                    "mode": "models",
                    "status_code": None,
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "target_url": target_url,
                    "models": [],
                    "detail": f"无法连接内网服务：{exc}",
                }
            latency_ms = round((time.perf_counter() - started) * 1000)
            models: list[str] = []
            try:
                data = resp.json()
                if isinstance(data, dict):
                    raw_items = data.get("data") if isinstance(data.get("data"), list) else data.get("models")
                    if isinstance(raw_items, list):
                        for item in raw_items[:50]:
                            if isinstance(item, dict):
                                model_id = item.get("id") or item.get("name") or item.get("model")
                                if model_id:
                                    models.append(str(model_id))
                            elif isinstance(item, str):
                                models.append(item)
            except ValueError:
                pass

            if 200 <= resp.status_code < 300:
                detail = f"连接成功，发现 {len(models)} 个模型。" if models else "连接成功（接口返回 200，但未解析到模型列表）。"
                return {
                    "ok": True,
                    "mode": "models",
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "target_url": target_url,
                    "models": models,
                    "detail": detail,
                }
            snippet = resp.text.strip()[:240]
            return {
                "ok": False,
                "mode": "models",
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "target_url": target_url,
                "models": models,
                "detail": f"内网接口返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else ""),
            }

        # mode == "chat"
        chosen_model = (model or "").strip()
        if not chosen_model:
            models_probe = await self.test_upstream(
                mode="models",
                upstream_base_url=base_url,
                upstream_api_key=api_key,
            )
            if models_probe.get("models"):
                chosen_model = str(models_probe["models"][0])
            else:
                raise ValueError("请先填写模型名称，或先点击「测试连通 / 拉取模型」自动获取模型")

        prompt_text = (message or "").strip() or "请简短回复 OK"
        target_url = build_upstream_url(base_url, "v1/chat/completions")
        payload = {
            "model": chosen_model,
            "messages": [{"role": "user", "content": prompt_text}],
            "max_tokens": 64,
            "stream": False,
        }
        started = time.perf_counter()
        try:
            resp = await client.post(target_url, headers=headers, json=payload, timeout=timeout)
        except httpx.RequestError as exc:
            return {
                "ok": False,
                "mode": "chat",
                "status_code": None,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "target_url": target_url,
                "model": chosen_model,
                "reply": "",
                "detail": f"请求内网对话接口失败：{exc}",
            }
        latency_ms = round((time.perf_counter() - started) * 1000)

        reply = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                choices = data.get("choices")
                if isinstance(choices, list) and choices:
                    first = choices[0]
                    if isinstance(first, dict):
                        msg_obj = first.get("message")
                        if isinstance(msg_obj, dict):
                            reply = str(msg_obj.get("content") or msg_obj.get("reasoning_content") or "").strip()
                        elif first.get("text"):
                            reply = str(first.get("text")).strip()
        except ValueError:
            pass

        if 200 <= resp.status_code < 300:
            return {
                "ok": True,
                "mode": "chat",
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "target_url": target_url,
                "model": chosen_model,
                "reply": reply,
                "detail": "对话接口测试成功。" if reply else "对话接口返回 200，但回复正文为空。",
            }

        snippet = resp.text.strip()[:240]
        return {
            "ok": False,
            "mode": "chat",
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "target_url": target_url,
            "model": chosen_model,
            "reply": "",
            "detail": f"对话接口返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else ""),
        }


relay_service = LlmRelayService()
