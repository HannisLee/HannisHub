"""LLM API 中转站：校验外部中转密钥后，将请求透明转发至内网 LLM API（支持 SSE 流式响应）。"""

from __future__ import annotations

import hmac
import json
import math
import re
import secrets
import struct
import time
import uuid
from datetime import datetime, timezone
from email.parser import BytesParser
from email.policy import default as email_default_policy
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from core.auth import get_settings_section, update_settings_section
from core.responses_bridge import (
    chat_json_to_responses_json,
    chat_sse_to_responses_sse,
    responses_to_chat_request,
)
from model_manager import ai_settings as ai_settings_module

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
        "enabled_provider_ids": None,
        "asr_enabled": False,
        "asr_upstream_base_url": "",
        "asr_upstream_api_key": "",
        "asr_default_model": "",
        "prompts_enabled": False,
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

    raw_provider_ids = raw.get("enabled_provider_ids", base.get("enabled_provider_ids"))
    enabled_provider_ids: list[str] | None
    if raw_provider_ids is None:
        enabled_provider_ids = None
    elif isinstance(raw_provider_ids, list):
        seen_ids: set[str] = set()
        enabled_provider_ids = []
        for item in raw_provider_ids:
            pid = str(item or "").strip()
            if pid and pid not in seen_ids:
                seen_ids.add(pid)
                enabled_provider_ids.append(pid)
    else:
        raise ValueError("enabled_provider_ids 必须为字符串列表")

    asr_enabled = bool(raw.get("asr_enabled", base.get("asr_enabled", False)))
    asr_upstream_base_url = _validate_http_url(
        str(raw.get("asr_upstream_base_url", base.get("asr_upstream_base_url", ""))),
        "自定义内网 ASR 地址",
    )
    asr_upstream_api_key = str(raw.get("asr_upstream_api_key", base.get("asr_upstream_api_key", ""))).strip()
    asr_default_model = str(raw.get("asr_default_model", base.get("asr_default_model", ""))).strip()
    prompts_enabled = bool(raw.get("prompts_enabled", base.get("prompts_enabled", False)))

    if enabled and not upstream_base_url and not enabled_provider_ids:
        # 若用户尚未手动配置 enabled_provider_ids（None）且 AI 能力中有可用供应商，也允许启用
        if enabled_provider_ids is not None or not _available_ai_providers():
            raise ValueError("启用中转站前请先填写内网 LLM API 地址或启用至少一个 AI 能力供应商")

    return {
        "enabled": enabled,
        "upstream_base_url": upstream_base_url,
        "upstream_api_key": upstream_api_key,
        "relay_api_key": relay_api_key,
        "public_base_url": public_base_url,
        "timeout_seconds": timeout_seconds,
        "idle_stop_minutes": idle_stop_minutes,
        "enabled_provider_ids": enabled_provider_ids,
        "asr_enabled": asr_enabled,
        "asr_upstream_base_url": asr_upstream_base_url,
        "asr_upstream_api_key": asr_upstream_api_key,
        "asr_default_model": asr_default_model,
        "prompts_enabled": prompts_enabled,
    }


_VERSION_SUFFIX_RE = re.compile(r"/v\d+$", re.IGNORECASE)


def build_upstream_url(upstream_base_url: str, path: str, query: str = "") -> str:
    """将请求子路径与上游基础地址智能拼接，兼容 /v1 与 /v4（如智谱 GLM）避免路径重复。"""
    base = upstream_base_url.strip().rstrip("/")
    clean_path = path.lstrip("/")
    if _VERSION_SUFFIX_RE.search(base) and (clean_path == "v1" or clean_path.startswith("v1/")):
        clean_path = clean_path[2:].lstrip("/")
    target = f"{base}/{clean_path}" if clean_path else base
    if query:
        target = f"{target}?{query}"
    return target


def _available_ai_providers() -> list[dict[str, Any]]:
    """读取「AI 能力」中已配置 base_url 的供应商列表，并汇总其模型列表。"""
    providers: list[dict[str, Any]] = []
    try:
        connections = ai_settings_module.get_ai_connections()
    except Exception:
        return providers
    for conn in connections:
        base_url = str(conn.get("base_url") or "").strip().rstrip("/")
        if not base_url:
            continue
        models: list[str] = []
        seen: set[str] = set()
        for m in (conn.get("models") or []):
            name = str(m or "").strip()
            if name and name not in seen:
                seen.add(name)
                models.append(name)
        default_model = str(conn.get("model") or "").strip()
        if default_model and default_model not in seen:
            models.insert(0, default_model)
        providers.append({
            "id": str(conn.get("id") or ""),
            "name": str(conn.get("name") or "").strip() or "未命名供应商",
            "base_url": base_url,
            "api_key": str(conn.get("api_key") or "").strip(),
            "default_model": default_model,
            "models": models,
        })
    return providers


def _enabled_ai_providers(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """返回当前在中转站中已启用的 AI 能力供应商（enabled_provider_ids 为 None 时默认全部启用）。"""
    all_providers = _available_ai_providers()
    selected = cfg.get("enabled_provider_ids")
    if selected is None:
        return all_providers
    selected_set = set(selected)
    return [p for p in all_providers if p["id"] in selected_set]


def resolve_provider_for_model(model_name: str, providers: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """根据请求中的 model 匹配已启用的 AI 能力供应商，返回 (provider, 实际转发模型名)。"""
    cleaned = model_name.strip()
    if not cleaned:
        return None, cleaned

    # 1. 优先精确匹配某个供应商的模型列表或默认模型
    for provider in providers:
        if cleaned in provider["models"] or (provider["default_model"] and cleaned == provider["default_model"]):
            return provider, cleaned

    # 2. 支持 "供应商名/模型名" 前缀路由（如 GLM/glm-5.3、DeepSeek/deepseek-v4-pro）
    if "/" in cleaned:
        prefix, real_model = cleaned.split("/", 1)
        prefix_lower = prefix.strip().lower()
        real_model = real_model.strip()
        if prefix_lower and real_model:
            for provider in providers:
                if provider["name"].strip().lower() == prefix_lower or provider["id"].lower() == prefix_lower:
                    return provider, real_model

    return None, cleaned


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


MAX_ASR_TRANSCRIPTION_BYTES = 128 * 1024 * 1024
MAX_ASR_REALTIME_BYTES = 16 * 1024 * 1024
_ASR_PLACEHOLDER_MODELS = frozenset({"", "whisper-1", "auto", "default", "asr"})


def _build_silent_wav(duration_seconds: float = 0.5, sample_rate: int = 16000) -> bytes:
    """生成一段静音 16kHz 16-bit 单声道 WAV，用于 ASR 连通性探活。"""
    num_samples = max(1, int(sample_rate * duration_seconds))
    data_bytes = num_samples * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_bytes,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_bytes,
    )
    return header + (b"\x00" * data_bytes)


def _clean_asr_text(raw: Any) -> str:
    """提取并清洗 ASR 文本（兼容 Qwen3-ASR 的 <asr_text> 标签与噪声重复防护）。"""
    text: Any = raw
    if isinstance(raw, dict):
        text = raw.get("text")
        if not isinstance(text, str):
            choices = raw.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                msg = choices[0].get("message")
                if isinstance(msg, dict):
                    text = msg.get("content")
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(r"language\s+\S+\s*<asr_text>", " ", text, flags=re.I)
    cleaned = cleaned.replace("<asr_text>", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned:
        compact = re.sub(r"[\s\W]+", "", cleaned, flags=re.UNICODE)
        if len(compact) >= 240 and len(set(compact)) / len(compact) < 0.02:
            return ""
    return cleaned


def _asr_completion_tokens_cap(duration_seconds: float) -> int:
    """按音频时长估算最大输出 token，避免短语音静音/噪声触发无限重复。"""
    safe_duration = max(1.0, min(60.0, float(duration_seconds or 10.0)))
    return max(64, min(2048, math.ceil(safe_duration * 24)))


def build_asr_transcription_url(upstream_base_url: str) -> str:
    """将自定义 ASR 地址解析为 /v1/audio/transcriptions 端点，兼容已填完整路径的情况。"""
    base = upstream_base_url.strip().rstrip("/")
    lower = base.lower()
    if lower.endswith("/audio/transcriptions") or lower.endswith("/transcribe"):
        return base
    return build_upstream_url(base, "v1/audio/transcriptions")


def _parse_multipart_form(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes, str]]]:
    """使用标准库解析 multipart/form-data，避免依赖 python-multipart。"""
    header_bytes = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = BytesParser(policy=email_default_policy).parsebytes(header_bytes + body)
    if not msg.is_multipart():
        raise ValueError("请求体不是有效的 multipart/form-data")
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes, str]] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            mime = part.get_content_type() or "application/octet-stream"
            files[name] = (filename, payload, mime)
        else:
            fields[name] = payload.decode("utf-8", errors="replace")
    return fields, files


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    """按上限流式读取请求体，超出时抛出 ValueError。"""
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise ValueError(f"请求体超过 {max_bytes // (1024 * 1024)} MB 限制")
        chunks.append(chunk)
    return b"".join(chunks)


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
        # 记录已知不支持 /responses 的上游 base_url，后续请求直接走 /chat/completions 桥接
        self._no_responses_bases: set[str] = set()
        # ASR 中转状态与受管本机 ASR 注入钩子
        self.asr_total_requests = 0
        self.asr_failed_requests = 0
        self.asr_last_request_at: str | None = None
        self.asr_last_error: str | None = None
        self._local_asr_provider: Callable[[], dict[str, Any]] | None = None
        self._local_asr_model_resolver: Callable[[list[Any]], str] | None = None
        # 提示词同步中转状态与提示词存储模块注入
        self.prompts_total_requests = 0
        self.prompts_failed_requests = 0
        self.prompts_last_request_at: str | None = None
        self.prompts_last_error: str | None = None
        self._prompt_store: Any = None

    def configure_prompt_store(self, prompt_module: Any) -> None:
        """由 Hub 注入 prompt_service.app 模块，实现与本机提示词共用同一存储。"""
        self._prompt_store = prompt_module

    def configure_local_asr(
        self,
        provider: Callable[[], dict[str, Any]] | None,
        model_resolver: Callable[[list[Any]], str] | None = None,
    ) -> None:
        """由 Hub 注入本机受管 ASR 进程探测钩子，避免循环依赖。"""
        self._local_asr_provider = provider
        self._local_asr_model_resolver = model_resolver

    def _inspect_local_asr(self) -> dict[str, Any]:
        """读取当前运行中的本机受管 ASR 服务信息。"""
        if not callable(self._local_asr_provider):
            return {"available": False, "name": "", "port": None, "model": ""}
        try:
            item = self._local_asr_provider()
        except HTTPException:
            return {"available": False, "name": "", "port": None, "model": ""}
        except Exception:
            return {"available": False, "name": "", "port": None, "model": ""}
        if not isinstance(item, dict) or not item.get("port"):
            return {"available": False, "name": "", "port": None, "model": ""}
        model_name = ""
        if callable(self._local_asr_model_resolver):
            try:
                model_name = str(self._local_asr_model_resolver(item.get("command") or []) or "").strip()
            except Exception:
                model_name = ""
        if not model_name:
            model_name = str(item.get("display_name") or "Qwen3-ASR-1.7B").strip()
        return {
            "available": True,
            "name": str(item.get("display_name") or "本机 ASR").strip(),
            "port": int(item["port"]),
            "model": model_name,
        }

    def _resolve_asr_target(
        self,
        cfg: dict[str, Any],
        *,
        override_base_url: str | None = None,
        override_api_key: str | None = None,
        override_default_model: str | None = None,
    ) -> tuple[str, str, str, str]:
        """解析 ASR 目标，返回 (source, target_url, api_key, default_model)。"""
        custom_base = (
            cfg.get("asr_upstream_base_url") or ""
            if override_base_url is None
            else _validate_http_url(str(override_base_url), "自定义内网 ASR 地址")
        )
        if custom_base:
            api_key = (
                cfg.get("asr_upstream_api_key") or ""
                if override_api_key is None
                else str(override_api_key).strip()
            )
            default_model = (
                cfg.get("asr_default_model") or ""
                if override_default_model is None
                else str(override_default_model).strip()
            )
            return "custom", build_asr_transcription_url(custom_base), api_key, default_model

        local = self._inspect_local_asr()
        if local["available"] and local["port"]:
            target_url = f"http://127.0.0.1:{local['port']}/v1/audio/transcriptions"
            return "local", target_url, "", local["model"]

        return "none", "", "", ""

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
        all_providers = _available_ai_providers()
        selected_ids = cfg.get("enabled_provider_ids")
        enabled_set = {p["id"] for p in all_providers} if selected_ids is None else set(selected_ids)
        public_providers = [
            {
                "id": p["id"],
                "name": p["name"],
                "base_url": p["base_url"],
                "default_model": p["default_model"],
                "models": p["models"],
                "has_api_key": bool(p["api_key"]),
                "enabled": p["id"] in enabled_set,
            }
            for p in all_providers
        ]
        local_asr = self._inspect_local_asr()
        if cfg.get("asr_upstream_base_url"):
            asr_source = "custom"
        elif local_asr["available"]:
            asr_source = "local"
        else:
            asr_source = "none"
        prompt_count = 0
        group_count = 0
        if self._prompt_store is not None:
            try:
                p_data = self._prompt_store._read_settings()
                prompt_count = len(p_data.get("prompts") or [])
                group_count = len(p_data.get("groups") or [])
            except Exception:
                pass
        return {
            "config": cfg,
            "providers": public_providers,
            "active_requests": self.active_requests,
            "total_requests": self.total_requests,
            "failed_requests": self.failed_requests,
            "auth_failures": self.auth_failures,
            "last_request_at": self.last_request_at,
            "last_error": self.last_error,
            "asr_status": {
                "effective_source": asr_source,
                "local_asr": local_asr,
                "total_requests": self.asr_total_requests,
                "failed_requests": self.asr_failed_requests,
                "last_request_at": self.asr_last_request_at,
                "last_error": self.asr_last_error,
            },
            "prompts_status": {
                "prompt_count": prompt_count,
                "group_count": group_count,
                "total_requests": self.prompts_total_requests,
                "failed_requests": self.prompts_failed_requests,
                "last_request_at": self.prompts_last_request_at,
                "last_error": self.prompts_last_error,
            },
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
        if not cfg["asr_enabled"]:
            self.asr_last_error = None
        if not cfg["prompts_enabled"]:
            self.prompts_last_error = None
        return self.status_snapshot()

    def rotate_api_key(self) -> dict[str, Any]:
        return self.apply_config({"relay_api_key": generate_relay_api_key()})

    async def _aggregate_models_response(self, cfg: dict[str, Any], providers: list[dict[str, Any]]) -> JSONResponse:
        """聚合内网默认服务（若在线）与所有已启用 AI 能力供应商的模型列表。"""
        items: list[dict[str, Any]] = []
        seen: set[str] = set()

        upstream_base = cfg.get("upstream_base_url") or ""
        if upstream_base:
            headers: dict[str, str] = {"Accept": "application/json"}
            if cfg.get("upstream_api_key"):
                headers["Authorization"] = f"Bearer {cfg['upstream_api_key']}"
            try:
                client = self._get_client()
                resp = await client.get(
                    build_upstream_url(upstream_base, "v1/models"),
                    headers=headers,
                    timeout=httpx.Timeout(2.5, connect=1.0),
                )
                if 200 <= resp.status_code < 300:
                    data = resp.json()
                    raw_list = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else []
                    for entry in raw_list:
                        if isinstance(entry, dict) and entry.get("id"):
                            mid = str(entry["id"])
                            if mid not in seen:
                                seen.add(mid)
                                items.append(entry)
            except Exception:
                # 内网 llama.cpp 未启动或休眠时不影响返回云端供应商模型列表
                pass

        for provider in providers:
            for model_id in provider["models"]:
                if model_id in seen:
                    continue
                seen.add(model_id)
                items.append({
                    "id": model_id,
                    "object": "model",
                    "created": 0,
                    "owned_by": provider["name"],
                })

        return JSONResponse(
            {"object": "list", "data": items},
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def forward(self, request: Request, path: str) -> Response:
        """接收外部请求，校验中转密钥后分发至 ASR 中转或按模型名路由至对应 LLM 上游。"""
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=_CORS_HEADERS)

        cfg = self.load_config()
        clean_path = path.strip("/")

        # ASR 中转专用路由：独立于 LLM 中转总开关，但复用同一个 relay_api_key 鉴权
        if clean_path in {
            "v1/audio/transcriptions",
            "audio/transcriptions",
            "asr/realtime",
            "v1/asr/realtime",
            "asr/health",
            "v1/asr/health",
        }:
            return await self._dispatch_asr(request, clean_path, cfg)

        # 提示词同步中转路由：独立开关，复用同一个 relay_api_key 鉴权，与本机提示词共用存储
        if (
            clean_path in {"prompts", "v1/prompts"}
            or clean_path.startswith("prompts/")
            or clean_path.startswith("v1/prompts/")
        ):
            return await self._dispatch_prompts(request, clean_path, cfg)

        if not cfg["enabled"]:
            return _openai_error(503, "LLM 中转站未启用", "service_unavailable")

        token, auth_source = extract_client_api_key(request.headers)
        if not token or not hmac.compare_digest(token, cfg["relay_api_key"]):
            self.auth_failures += 1
            return _openai_error(401, "无效的中转 API Key", "authentication_error")

        enabled_providers = _enabled_ai_providers(cfg)

        # GET /relay/v1/models 或 /relay/models：有启用供应商时聚合返回全部模型
        if request.method == "GET" and clean_path in {"v1/models", "models"} and enabled_providers:
            self.total_requests += 1
            self.last_request_at = datetime.now(timezone.utc).isoformat()
            return await self._aggregate_models_response(cfg, enabled_providers)

        body = await request.body()
        routed_provider: dict[str, Any] | None = None
        parsed_body: dict[str, Any] | None = None

        # 解析 JSON 请求体，用于按 model 路由供应商及 /responses 协议桥接
        if body:
            content_type_req = (request.headers.get("content-type") or "").lower()
            if "json" in content_type_req or body.lstrip().startswith(b"{"):
                try:
                    raw_parsed = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raw_parsed = None
                if isinstance(raw_parsed, dict):
                    parsed_body = raw_parsed
                    if enabled_providers and isinstance(parsed_body.get("model"), str):
                        requested_model = parsed_body["model"]
                        matched, rewritten_model = resolve_provider_for_model(requested_model, enabled_providers)
                        if matched is not None:
                            routed_provider = matched
                            if rewritten_model != requested_model:
                                parsed_body["model"] = rewritten_model
                                body = json.dumps(parsed_body, ensure_ascii=False).encode("utf-8")

        if routed_provider is not None:
            target_base = routed_provider["base_url"]
            target_api_key = routed_provider["api_key"]
            is_local_upstream = False
        else:
            target_base = cfg.get("upstream_base_url") or ""
            target_api_key = cfg.get("upstream_api_key") or ""
            is_local_upstream = True
            if not target_base:
                return _openai_error(503, "未配置内网 LLM API 地址，且请求模型未命中已启用的供应商", "service_unavailable")

        target_url = build_upstream_url(target_base, path, request.url.query)

        # 构造转发请求头：过滤逐跳头与原中转鉴权头，按需注入目标上游鉴权头
        forward_headers: list[tuple[str, str]] = []
        for key, value in request.headers.raw:
            lower = key.decode("latin-1").lower()
            if lower in _HOP_BY_HOP_HEADERS or lower in _AUTH_HEADER_NAMES:
                continue
            forward_headers.append((key.decode("latin-1"), value.decode("latin-1")))
        forward_headers.append(("Accept-Encoding", "identity"))

        if target_api_key:
            if auth_source == "x-api-key":
                forward_headers.append(("x-api-key", target_api_key))
            elif auth_source == "x-goog-api-key":
                forward_headers.append(("x-goog-api-key", target_api_key))
            else:
                forward_headers.append(("Authorization", f"Bearer {target_api_key}"))

        client = self._get_client()
        timeout = httpx.Timeout(float(cfg["timeout_seconds"]), connect=10.0)
        is_responses_req = (
            request.method == "POST"
            and clean_path in {"v1/responses", "responses"}
            and isinstance(parsed_body, dict)
        )

        self.active_requests += 1
        self.total_requests += 1
        self.last_request_at = datetime.now(timezone.utc).isoformat()
        if is_local_upstream:
            self.touch_activity()

        # 若该上游已知不支持 /responses，直接走 /chat/completions 桥接，免去一次 404 往返
        if is_responses_req and target_base in self._no_responses_bases:
            return await self._forward_responses_via_chat(
                client=client,
                target_base=target_base,
                query=request.url.query,
                forward_headers=forward_headers,
                resp_body=parsed_body,
                timeout=timeout,
                is_local_upstream=is_local_upstream,
            )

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
            self.last_error = f"上游 API 响应超时：{exc}"
            return _openai_error(504, "上游 LLM API 响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"连接上游 API 失败：{exc}"
            return _openai_error(502, f"连接上游 LLM API 失败：{exc}", "bad_gateway")

        # 若上游不支持 /responses（返回 404 / 405），自动记录并降级为 /chat/completions 协议转换
        if is_responses_req and upstream_resp.status_code in {404, 405}:
            await upstream_resp.aclose()
            self._no_responses_bases.add(target_base)
            return await self._forward_responses_via_chat(
                client=client,
                target_base=target_base,
                query=request.url.query,
                forward_headers=forward_headers,
                resp_body=parsed_body,
                timeout=timeout,
                is_local_upstream=is_local_upstream,
            )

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
                self.last_error = f"流式读取上游响应中断：{exc}"
            finally:
                await upstream_resp.aclose()
                self.active_requests = max(0, self.active_requests - 1)
                if is_local_upstream:
                    self.touch_activity()

        return StreamingResponse(
            _stream_body(),
            status_code=upstream_resp.status_code,
            headers=response_headers,
            media_type=content_type or None,
        )

    async def _forward_responses_via_chat(
        self,
        *,
        client: httpx.AsyncClient,
        target_base: str,
        query: str,
        forward_headers: list[tuple[str, str]],
        resp_body: dict[str, Any],
        timeout: httpx.Timeout,
        is_local_upstream: bool,
    ) -> Response:
        """将 /responses 请求转换为 /chat/completions 发给上游，再把响应转回 Responses API 格式。"""
        chat_body = responses_to_chat_request(resp_body)
        chat_bytes = json.dumps(chat_body, ensure_ascii=False).encode("utf-8")
        chat_url = build_upstream_url(target_base, "v1/chat/completions", query)

        # 确保 Content-Type 为 application/json
        chat_headers = [(k, v) for k, v in forward_headers if k.lower() != "content-type"]
        chat_headers.append(("Content-Type", "application/json"))

        upstream_req = client.build_request(
            method="POST",
            url=chat_url,
            headers=chat_headers,
            content=chat_bytes,
            timeout=timeout,
        )

        try:
            upstream_resp = await client.send(upstream_req, stream=True)
        except httpx.TimeoutException as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"上游 API 响应超时：{exc}"
            return _openai_error(504, "上游 LLM API 响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"连接上游 API 失败：{exc}"
            return _openai_error(502, f"连接上游 LLM API 失败：{exc}", "bad_gateway")

        # 上游返回错误状态码时原样透传错误体
        if upstream_resp.status_code >= 400:
            err_bytes = await upstream_resp.aread()
            err_ct = upstream_resp.headers.get("content-type", "application/json")
            status_code = upstream_resp.status_code
            await upstream_resp.aclose()
            self.active_requests = max(0, self.active_requests - 1)
            return Response(
                content=err_bytes,
                status_code=status_code,
                media_type=err_ct,
                headers={"Access-Control-Allow-Origin": "*"},
            )

        self.last_error = None
        fallback_model = str(chat_body.get("model") or "")
        upstream_ct = (upstream_resp.headers.get("content-type") or "").lower()

        if chat_body.get("stream") and "text/event-stream" in upstream_ct:
            async def _bridge_stream() -> AsyncIterator[bytes]:
                try:
                    async for chunk in chat_sse_to_responses_sse(
                        upstream_resp.aiter_lines(),
                        fallback_model=fallback_model,
                    ):
                        yield chunk
                except httpx.HTTPError as exc:
                    self.failed_requests += 1
                    self.last_error = f"流式桥接上游响应中断：{exc}"
                finally:
                    await upstream_resp.aclose()
                    self.active_requests = max(0, self.active_requests - 1)
                    if is_local_upstream:
                        self.touch_activity()

            return StreamingResponse(
                _bridge_stream(),
                status_code=200,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "Access-Control-Allow-Origin": "*",
                },
            )

        # 非流式响应转换
        try:
            raw = await upstream_resp.aread()
            data = json.loads(raw.decode("utf-8"))
            converted = chat_json_to_responses_json(data if isinstance(data, dict) else {}, fallback_model=fallback_model)
        finally:
            await upstream_resp.aclose()
            self.active_requests = max(0, self.active_requests - 1)
            if is_local_upstream:
                self.touch_activity()

        return JSONResponse(converted, status_code=200, headers={"Access-Control-Allow-Origin": "*"})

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

    async def _forward_responses_via_chat(
        self,
        *,
        client: httpx.AsyncClient,
        target_base: str,
        query: str,
        forward_headers: list[tuple[str, str]],
        resp_body: dict[str, Any],
        timeout: httpx.Timeout,
        is_local_upstream: bool,
    ) -> Response:
        """将 /responses 请求转换为 /chat/completions 发给上游，再把响应转回 Responses API 格式。"""
        chat_body = responses_to_chat_request(resp_body)
        chat_bytes = json.dumps(chat_body, ensure_ascii=False).encode("utf-8")
        chat_url = build_upstream_url(target_base, "v1/chat/completions", query)

        # 确保 Content-Type 为 application/json
        chat_headers = [(k, v) for k, v in forward_headers if k.lower() != "content-type"]
        chat_headers.append(("Content-Type", "application/json"))

        upstream_req = client.build_request(
            method="POST",
            url=chat_url,
            headers=chat_headers,
            content=chat_bytes,
            timeout=timeout,
        )

        try:
            upstream_resp = await client.send(upstream_req, stream=True)
        except httpx.TimeoutException as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"上游 API 响应超时：{exc}"
            return _openai_error(504, "上游 LLM API 响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.active_requests = max(0, self.active_requests - 1)
            self.failed_requests += 1
            self.last_error = f"连接上游 API 失败：{exc}"
            return _openai_error(502, f"连接上游 LLM API 失败：{exc}", "bad_gateway")

        # 上游返回错误状态码时原样透传错误体
        if upstream_resp.status_code >= 400:
            err_bytes = await upstream_resp.aread()
            err_ct = upstream_resp.headers.get("content-type", "application/json")
            status_code = upstream_resp.status_code
            await upstream_resp.aclose()
            self.active_requests = max(0, self.active_requests - 1)
            return Response(
                content=err_bytes,
                status_code=status_code,
                media_type=err_ct,
                headers={"Access-Control-Allow-Origin": "*"},
            )

        self.last_error = None
        fallback_model = str(chat_body.get("model") or "")
        upstream_ct = (upstream_resp.headers.get("content-type") or "").lower()

        if chat_body.get("stream") and "text/event-stream" in upstream_ct:
            async def _bridge_stream() -> AsyncIterator[bytes]:
                try:
                    async for chunk in chat_sse_to_responses_sse(
                        upstream_resp.aiter_lines(),
                        fallback_model=fallback_model,
                    ):
                        yield chunk
                except httpx.HTTPError as exc:
                    self.failed_requests += 1
                    self.last_error = f"流式桥接上游响应中断：{exc}"
                finally:
                    await upstream_resp.aclose()
                    self.active_requests = max(0, self.active_requests - 1)
                    if is_local_upstream:
                        self.touch_activity()

            return StreamingResponse(
                _bridge_stream(),
                status_code=200,
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                    "Access-Control-Allow-Origin": "*",
                },
            )

        # 非流式响应转换
        try:
            raw = await upstream_resp.aread()
            data = json.loads(raw.decode("utf-8"))
            converted = chat_json_to_responses_json(data if isinstance(data, dict) else {}, fallback_model=fallback_model)
        finally:
            await upstream_resp.aclose()
            self.active_requests = max(0, self.active_requests - 1)
            if is_local_upstream:
                self.touch_activity()

        return JSONResponse(converted, status_code=200, headers={"Access-Control-Allow-Origin": "*"})

    async def test_upstream(
        self,
        *,
        mode: str = "models",
        upstream_base_url: str | None = None,
        upstream_api_key: str | None = None,
        provider_id: str | None = None,
        model: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        """测试内网默认 LLM API 或指定 AI 能力供应商的连通性与对话接口。"""
        cfg = self.load_config()
        chosen_provider: dict[str, Any] | None = None
        if provider_id:
            for item in _available_ai_providers():
                if item["id"] == provider_id.strip():
                    chosen_provider = item
                    break
            if chosen_provider is None:
                raise ValueError(f"未找到 AI 能力供应商：{provider_id}")
            raw_base = chosen_provider["base_url"]
            api_key = chosen_provider["api_key"]
        else:
            raw_base = cfg["upstream_base_url"] if upstream_base_url is None else upstream_base_url
            api_key = cfg["upstream_api_key"] if upstream_api_key is None else str(upstream_api_key).strip()

        base_url = _validate_http_url(str(raw_base), "目标 LLM API 地址")
        if not base_url:
            raise ValueError("请先填写目标 LLM API 地址")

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
                    "detail": f"无法连接目标服务：{exc}",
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
                "detail": f"目标接口返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else ""),
            }

        # mode == "chat"
        chosen_model = (model or "").strip()
        if not chosen_model and chosen_provider and chosen_provider["default_model"]:
            chosen_model = chosen_provider["default_model"]
        if not chosen_model:
            models_probe = await self.test_upstream(
                mode="models",
                upstream_base_url=base_url,
                upstream_api_key=api_key,
                provider_id=provider_id,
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

    # ---------- ASR 语音中转 ----------

    async def _dispatch_asr(self, request: Request, clean_path: str, cfg: dict[str, Any]) -> Response:
        """统一处理 /relay 下的 ASR 语音中转接口。"""
        if not cfg.get("asr_enabled"):
            return _openai_error(503, "ASR 语音中转未启用", "service_unavailable")

        token, _ = extract_client_api_key(request.headers)
        if not token or not hmac.compare_digest(token, cfg["relay_api_key"]):
            self.auth_failures += 1
            return _openai_error(401, "无效的中转 API Key", "authentication_error")

        if clean_path in {"asr/health", "v1/asr/health"}:
            if request.method != "GET":
                return _openai_error(405, "仅支持 GET 请求", "method_not_allowed")
            return self._handle_asr_health(cfg)

        if request.method != "POST":
            return _openai_error(405, "仅支持 POST 请求", "method_not_allowed")

        if clean_path in {"asr/realtime", "v1/asr/realtime"}:
            return await self._forward_asr_realtime(request, cfg)
        return await self._forward_asr_transcriptions(request, cfg)

    def _handle_asr_health(self, cfg: dict[str, Any]) -> JSONResponse:
        source, target_url, _, model_name = self._resolve_asr_target(cfg)
        return JSONResponse(
            {
                "ok": source != "none",
                "enabled": True,
                "source": source,
                "model": model_name,
                "ready": bool(target_url),
            },
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _forward_asr_transcriptions(self, request: Request, cfg: dict[str, Any]) -> Response:
        """OpenAI /v1/audio/transcriptions 兼容中转接口。"""
        source, target_url, api_key, default_model = self._resolve_asr_target(cfg)
        if source == "none" or not target_url:
            return _openai_error(
                503,
                "本机 ASR 服务未运行，请先启动本机 ASR 或在中转站配置自定义内网 ASR 地址",
                "service_unavailable",
            )

        raw_ct = request.headers.get("content-type") or ""
        if "multipart/form-data" not in raw_ct.lower():
            return _openai_error(400, "请使用 multipart/form-data 上传音频字段 file", "invalid_request_error")

        try:
            raw_body = await _read_limited_body(request, MAX_ASR_TRANSCRIPTION_BYTES + 2 * 1024 * 1024)
        except ValueError as exc:
            return _openai_error(413, str(exc), "invalid_request_error")

        try:
            form_fields, files = _parse_multipart_form(raw_ct, raw_body)
        except Exception as exc:
            return _openai_error(400, f"解析 multipart 表单失败：{exc}", "invalid_request_error")

        file_entry = files.get("file")
        if file_entry is None:
            return _openai_error(400, "缺少音频文件字段 file", "invalid_request_error")

        filename, audio_bytes, file_mime = file_entry
        filename = filename or "audio.wav"
        file_mime = file_mime or "application/octet-stream"
        if not audio_bytes:
            return _openai_error(400, "音频文件内容为空", "invalid_request_error")
        if len(audio_bytes) > MAX_ASR_TRANSCRIPTION_BYTES:
            return _openai_error(413, "音频文件超过 128 MB 限制", "invalid_request_error")

        requested_format = form_fields.get("response_format", "json").strip().lower() or "json"
        if source == "local":
            # 本机受管 ASR 仅承载单一模型，统一替换为实际模型名以兼容 whisper-1 等通用客户端
            form_fields["model"] = default_model
            form_fields["response_format"] = "json"
        else:
            req_model = form_fields.get("model", "").strip()
            if default_model and req_model.lower() in _ASR_PLACEHOLDER_MODELS:
                form_fields["model"] = default_model
            if "response_format" not in form_fields:
                form_fields["response_format"] = "json"

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        self.asr_total_requests += 1
        self.asr_last_request_at = datetime.now(timezone.utc).isoformat()

        client = self._get_client()
        timeout = httpx.Timeout(float(cfg["timeout_seconds"]), connect=10.0)
        try:
            resp = await client.post(
                target_url,
                headers=headers,
                data=form_fields,
                files={"file": (filename, audio_bytes, file_mime)},
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            self.asr_failed_requests += 1
            self.asr_last_error = f"ASR 上游响应超时：{exc}"
            return _openai_error(504, "上游 ASR 服务响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.asr_failed_requests += 1
            self.asr_last_error = f"连接 ASR 上游失败：{exc}"
            return _openai_error(502, f"连接上游 ASR 服务失败：{exc}", "bad_gateway")

        if resp.status_code >= 400:
            self.asr_failed_requests += 1
            snippet = resp.text.strip()[:300]
            self.asr_last_error = f"ASR 上游返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else "")
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                media_type=resp.headers.get("content-type", "application/json"),
                headers={"Cache-Control": "no-store", **_CORS_HEADERS},
            )

        self.asr_last_error = None
        resp_ct = (resp.headers.get("content-type") or "").lower()
        if "json" in resp_ct or resp.text.lstrip().startswith("{"):
            try:
                payload = resp.json()
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                cleaned_text = _clean_asr_text(payload)
                if requested_format == "text":
                    return PlainTextResponse(
                        cleaned_text,
                        status_code=200,
                        headers={"Cache-Control": "no-store", **_CORS_HEADERS},
                    )
                payload["text"] = cleaned_text
                return JSONResponse(
                    payload,
                    status_code=200,
                    headers={"Cache-Control": "no-store", **_CORS_HEADERS},
                )

        if requested_format == "text":
            return PlainTextResponse(
                _clean_asr_text(resp.text),
                status_code=200,
                headers={"Cache-Control": "no-store", **_CORS_HEADERS},
            )
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "text/plain"),
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _forward_asr_realtime(self, request: Request, cfg: dict[str, Any]) -> Response:
        """低延迟实时语音分片转写接口：支持原始 audio/wav 或 multipart/form-data。"""
        source, target_url, api_key, default_model = self._resolve_asr_target(cfg)
        if source == "none" or not target_url:
            return _openai_error(
                503,
                "本机 ASR 服务未运行，请先启动本机 ASR 或在中转站配置自定义内网 ASR 地址",
                "service_unavailable",
            )

        raw_ct = request.headers.get("content-type") or ""
        content_type = raw_ct.split(";")[0].strip().lower()
        filename = "chunk.wav"
        file_mime = "audio/wav"
        language = ""
        req_model = ""

        if content_type == "multipart/form-data":
            try:
                raw_body = await _read_limited_body(request, MAX_ASR_REALTIME_BYTES + 1024 * 1024)
            except ValueError as exc:
                return _openai_error(413, str(exc), "invalid_request_error")
            try:
                mp_fields, mp_files = _parse_multipart_form(raw_ct, raw_body)
            except Exception as exc:
                return _openai_error(400, f"解析 multipart 表单失败：{exc}", "invalid_request_error")
            file_entry = mp_files.get("file")
            if file_entry is None:
                return _openai_error(400, "缺少音频文件字段 file", "invalid_request_error")
            filename, audio_bytes, file_mime = file_entry
            filename = filename or "chunk.wav"
            file_mime = file_mime or "audio/wav"
            language = str(mp_fields.get("language") or "").strip()
            req_model = str(mp_fields.get("model") or "").strip()
        else:
            if content_type and not (
                content_type.startswith("audio/") or content_type == "application/octet-stream"
            ):
                return _openai_error(415, "实时语音转写支持 audio/wav 或 multipart/form-data", "invalid_request_error")
            try:
                audio_bytes = await _read_limited_body(request, MAX_ASR_REALTIME_BYTES)
            except ValueError as exc:
                return _openai_error(413, str(exc), "invalid_request_error")
            file_mime = content_type if content_type.startswith("audio/") else "audio/wav"
            language = (request.query_params.get("language") or "").strip()
            req_model = (request.query_params.get("model") or "").strip()

        if len(audio_bytes) > MAX_ASR_REALTIME_BYTES:
            return _openai_error(413, "实时语音片段最大为 16 MB", "invalid_request_error")

        is_wav = file_mime in {"audio/wav", "audio/x-wav"} or audio_bytes[:4] == b"RIFF"
        if not audio_bytes or (is_wav and len(audio_bytes) <= 44):
            return JSONResponse(
                {"text": "", "engine": source},
                status_code=200,
                headers={"Cache-Control": "no-store", **_CORS_HEADERS},
            )

        form_fields: dict[str, Any] = {"response_format": "json"}
        if source == "local":
            form_fields["model"] = default_model
            if is_wav:
                duration = max(1.0, (len(audio_bytes) - 44) / 32000.0)
                form_fields["max_completion_tokens"] = _asr_completion_tokens_cap(duration)
        else:
            chosen_model = req_model
            if default_model and chosen_model.lower() in _ASR_PLACEHOLDER_MODELS:
                chosen_model = default_model
            if chosen_model:
                form_fields["model"] = chosen_model
        if language:
            form_fields["language"] = language

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        self.asr_total_requests += 1
        self.asr_last_request_at = datetime.now(timezone.utc).isoformat()

        client = self._get_client()
        timeout = httpx.Timeout(min(60.0, float(cfg["timeout_seconds"])), connect=5.0)
        try:
            resp = await client.post(
                target_url,
                headers=headers,
                data=form_fields,
                files={"file": (filename, audio_bytes, file_mime)},
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            self.asr_failed_requests += 1
            self.asr_last_error = f"实时 ASR 上游超时：{exc}"
            return _openai_error(504, "实时 ASR 服务响应超时", "gateway_timeout")
        except httpx.RequestError as exc:
            self.asr_failed_requests += 1
            self.asr_last_error = f"连接实时 ASR 失败：{exc}"
            return _openai_error(502, f"连接实时 ASR 服务失败：{exc}", "bad_gateway")

        if resp.status_code >= 400:
            self.asr_failed_requests += 1
            snippet = resp.text.strip()[:300]
            self.asr_last_error = f"实时 ASR 返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else "")
            return _openai_error(502, f"上游 ASR 返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else ""), "upstream_error")

        self.asr_last_error = None
        try:
            payload = resp.json()
            text = _clean_asr_text(payload)
        except ValueError:
            text = _clean_asr_text(resp.text)

        return JSONResponse(
            {"text": text, "engine": source},
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def test_asr_upstream(
        self,
        *,
        asr_upstream_base_url: str | None = None,
        asr_upstream_api_key: str | None = None,
        asr_default_model: str | None = None,
    ) -> dict[str, Any]:
        """发送一段 0.5 秒静音 WAV 测试 ASR 中转上游连通性。"""
        cfg = self.load_config()
        source, target_url, api_key, default_model = self._resolve_asr_target(
            cfg,
            override_base_url=asr_upstream_base_url,
            override_api_key=asr_upstream_api_key,
            override_default_model=asr_default_model,
        )
        if source == "none" or not target_url:
            raise ValueError("未检测到运行中的本机 ASR 服务，且未填写自定义内网 ASR 地址")

        wav_bytes = _build_silent_wav(0.5)
        form_fields: dict[str, Any] = {"response_format": "json"}
        if default_model:
            form_fields["model"] = default_model
        if source == "local":
            form_fields["max_completion_tokens"] = 64

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        client = self._get_client()
        timeout = httpx.Timeout(20.0, connect=5.0)
        started = time.perf_counter()
        try:
            resp = await client.post(
                target_url,
                headers=headers,
                data=form_fields,
                files={"file": ("probe.wav", wav_bytes, "audio/wav")},
                timeout=timeout,
            )
        except httpx.RequestError as exc:
            return {
                "ok": False,
                "source": source,
                "status_code": None,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "target_url": target_url,
                "model": default_model,
                "text": "",
                "detail": f"无法连接 ASR 服务：{exc}",
            }

        latency_ms = round((time.perf_counter() - started) * 1000)
        if 200 <= resp.status_code < 300:
            try:
                text = _clean_asr_text(resp.json())
            except ValueError:
                text = _clean_asr_text(resp.text)
            source_label = "本机受管 ASR" if source == "local" else "自定义内网 ASR"
            return {
                "ok": True,
                "source": source,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "target_url": target_url,
                "model": default_model,
                "text": text,
                "detail": f"{source_label} 连通性测试通过（HTTP {resp.status_code}）。",
            }

        snippet = resp.text.strip()[:240]
        return {
            "ok": False,
            "source": source,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "target_url": target_url,
            "model": default_model,
            "text": "",
            "detail": f"ASR 接口返回 HTTP {resp.status_code}" + (f"：{snippet}" if snippet else ""),
        }

    # ---------- 提示词云端同步中转 ----------

    async def _dispatch_prompts(self, request: Request, clean_path: str, cfg: dict[str, Any]) -> Response:
        """统一处理 /relay/prompts* 接口：校验中转密钥并直接读写本机提示词存储。"""
        if not cfg.get("prompts_enabled"):
            return _openai_error(503, "提示词同步中转未启用", "service_unavailable")

        token, _ = extract_client_api_key(request.headers)
        if not token or not hmac.compare_digest(token, cfg["relay_api_key"]):
            self.auth_failures += 1
            return _openai_error(401, "无效的中转 API Key", "authentication_error")

        store = self._prompt_store
        if store is None:
            return _openai_error(503, "提示词存储服务未初始化", "service_unavailable")

        # 去掉可选 v1/ 前缀与 prompts 前缀，得到子路径
        sub = clean_path[3:] if clean_path.startswith("v1/") else clean_path
        rest = sub[len("prompts"):].strip("/")

        self.prompts_total_requests += 1
        self.prompts_last_request_at = datetime.now(timezone.utc).isoformat()

        try:
            method = request.method.upper()
            if not rest:
                if method == "GET":
                    return self._handle_prompts_list(request, store)
                if method == "POST":
                    return await self._handle_prompts_create(request, store)
                return _openai_error(405, "仅支持 GET 或 POST 请求", "method_not_allowed")

            if rest == "sync":
                if method != "POST":
                    return _openai_error(405, "同步接口仅支持 POST 请求", "method_not_allowed")
                return await self._handle_prompts_sync(request, store)

            parts = rest.split("/")
            prompt_id = parts[0]
            if len(parts) == 2 and parts[1] == "favorite":
                if method not in {"PUT", "PATCH"}:
                    return _openai_error(405, "收藏接口仅支持 PUT / PATCH 请求", "method_not_allowed")
                return await self._handle_prompts_favorite(prompt_id, request, store)

            if len(parts) == 1:
                if method == "GET":
                    return self._handle_prompts_get(prompt_id, store)
                if method in {"PUT", "PATCH"}:
                    return await self._handle_prompts_update(prompt_id, request, store)
                if method == "DELETE":
                    return self._handle_prompts_delete(prompt_id, store)
                return _openai_error(405, "不支持的请求方法", "method_not_allowed")

            return _openai_error(404, "未找到对应的提示词同步接口", "not_found")
        except HTTPException as exc:
            if exc.status_code >= 500:
                self.prompts_failed_requests += 1
                self.prompts_last_error = str(exc.detail)
            return _openai_error(exc.status_code, str(exc.detail), "prompt_relay_error")
        except Exception as exc:
            self.prompts_failed_requests += 1
            self.prompts_last_error = str(exc)[:300]
            return _openai_error(500, f"提示词同步处理异常：{exc}", "internal_error")

    def _handle_prompts_list(self, request: Request, store: Any) -> JSONResponse:
        prompts = store._sorted_prompts()
        since = (request.query_params.get("since") or "").strip()
        if since:
            prompts = [p for p in prompts if str(p.get("updated_at") or "") >= since]
        keyword = (request.query_params.get("q") or "").strip().lower()
        if keyword:
            prompts = [
                p for p in prompts
                if keyword in str(p.get("content") or "").lower()
                or keyword in str(p.get("raw_content") or "").lower()
                or keyword in str(p.get("polished_content") or "").lower()
            ]
        total = len(prompts)
        raw_limit = (request.query_params.get("limit") or "").strip()
        if raw_limit:
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="limit 必须为正整数") from exc
            if limit > 0:
                prompts = prompts[:limit]
        self.prompts_last_error = None
        return JSONResponse(
            {
                "prompts": prompts,
                "groups": store._group_list(),
                "total": total,
                "server_time": store._now_iso(),
            },
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    def _handle_prompts_get(self, prompt_id: str, store: Any) -> JSONResponse:
        data = store._read_settings()
        item = store._find_prompt(data["prompts"], prompt_id)
        if item is None:
            raise HTTPException(status_code=404, detail="提示词不存在")
        self.prompts_last_error = None
        return JSONResponse(
            store._public_prompt(item),
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _handle_prompts_create(self, request: Request, store: Any) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

        content = store._normalize_content(payload)
        raw_content = (
            store._normalize_text(payload, "raw_content", required=True)
            if "raw_content" in payload and payload.get("raw_content") is not None
            else content
        )
        polished_content = store._normalize_text(payload, "polished_content", required=False)
        favorite = bool(payload.get("favorite", False))
        custom_id = str(payload.get("id") or "").strip()
        if custom_id and not re.fullmatch(r"[a-zA-Z0-9_-]{4,80}", custom_id):
            raise HTTPException(status_code=400, detail="自定义 id 仅支持 4–80 位字母、数字、下划线或短横线")

        now = store._now_iso()
        created_at = str(payload.get("created_at") or "").strip() or now
        updated_at = str(payload.get("updated_at") or "").strip() or created_at

        with store._SETTINGS_LOCK:
            data = store._read_settings()
            if custom_id and store._find_prompt(data["prompts"], custom_id) is not None:
                raise HTTPException(status_code=409, detail="提示词 ID 已存在，请改用 PUT 更新或使用 /sync 同步")
            group_id = store._resolve_group_id(data["groups"], payload.get("group_id")) if "group_id" in payload else store.UNGROUPED_ID
            item = {
                "id": custom_id or f"prompt_{uuid.uuid4().hex[:12]}",
                "content": content,
                "raw_content": raw_content,
                "polished_content": polished_content,
                "group_id": group_id,
                "favorite": favorite,
                "created_at": created_at,
                "updated_at": updated_at,
            }
            data["prompts"].append(item)
            store._write_settings(data)

        self.prompts_last_error = None
        return JSONResponse(
            store._public_prompt(item),
            status_code=201,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _handle_prompts_update(self, prompt_id: str, request: Request, store: Any) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

        content = store._normalize_content(payload) if "content" in payload else None
        raw_content = store._normalize_text(payload, "raw_content", required=True) if "raw_content" in payload else None
        polished_content = store._normalize_text(payload, "polished_content", required=False) if "polished_content" in payload else None
        has_favorite = "favorite" in payload
        if has_favorite and type(payload.get("favorite")) is not bool:
            raise HTTPException(status_code=400, detail="favorite 必须是布尔值")

        with store._SETTINGS_LOCK:
            data = store._read_settings()
            item = store._find_prompt(data["prompts"], prompt_id)
            if item is None:
                raise HTTPException(status_code=404, detail="提示词不存在")
            if (
                content is None
                and raw_content is None
                and polished_content is None
                and "group_id" not in payload
                and not has_favorite
            ):
                raise HTTPException(status_code=400, detail="没有需要更新的字段")
            if "group_id" in payload:
                item["group_id"] = store._resolve_group_id(data["groups"], payload.get("group_id"))
            if content is not None:
                item["content"] = content
            if raw_content is not None:
                item["raw_content"] = raw_content
            if polished_content is not None:
                item["polished_content"] = polished_content
            if has_favorite:
                item["favorite"] = payload["favorite"]
            if not payload.get("preserve_timestamp"):
                item["updated_at"] = str(payload.get("updated_at") or "").strip() or store._now_iso()
            store._write_settings(data)
            updated = dict(item)

        self.prompts_last_error = None
        return JSONResponse(
            store._public_prompt(updated),
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _handle_prompts_favorite(self, prompt_id: str, request: Request, store: Any) -> JSONResponse:
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict) or type(payload.get("favorite")) is not bool:
            raise HTTPException(status_code=400, detail="favorite 必须是布尔值")

        with store._SETTINGS_LOCK:
            data = store._read_settings()
            item = store._find_prompt(data["prompts"], prompt_id)
            if item is None:
                raise HTTPException(status_code=404, detail="提示词不存在")
            item["favorite"] = payload["favorite"]
            item["updated_at"] = store._now_iso()
            store._write_settings(data)
            updated = dict(item)

        self.prompts_last_error = None
        return JSONResponse(
            store._public_prompt(updated),
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    def _handle_prompts_delete(self, prompt_id: str, store: Any) -> JSONResponse:
        with store._SETTINGS_LOCK:
            data = store._read_settings()
            item = store._find_prompt(data["prompts"], prompt_id)
            if item is None:
                raise HTTPException(status_code=404, detail="提示词不存在")
            data["prompts"] = [
                current for current in data["prompts"]
                if str(current.get("id")) != prompt_id
            ]
            store._write_settings(data)

        self.prompts_last_error = None
        return JSONResponse(
            {"ok": True, "id": prompt_id},
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )

    async def _handle_prompts_sync(self, request: Request, store: Any) -> JSONResponse:
        """批量双向同步：幂等合并客户端提示词列表与删除列表，并返回最新云端全量列表。"""
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="请求体必须是有效 JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")

        raw_items = payload.get("items") or []
        raw_deleted = payload.get("deleted_ids") or []
        if not isinstance(raw_items, list) or not isinstance(raw_deleted, list):
            raise HTTPException(status_code=400, detail="items 与 deleted_ids 必须为数组")
        if len(raw_items) > 2000 or len(raw_deleted) > 2000:
            raise HTTPException(status_code=400, detail="单次同步条目不能超过 2000 条")

        created = 0
        updated = 0
        skipped = 0
        deleted = 0
        now = store._now_iso()

        with store._SETTINGS_LOCK:
            data = store._read_settings()
            prompts = data["prompts"]
            known_groups = {str(g.get("id")) for g in data["groups"]}
            by_id = {str(item.get("id")): item for item in prompts if item.get("id")}
            dedupe_keys = {
                (str(item.get("content") or ""), str(item.get("created_at") or ""))
                for item in prompts
            }

            deleted_set = {str(pid or "").strip() for pid in raw_deleted if str(pid or "").strip()}
            if deleted_set:
                before = len(prompts)
                prompts[:] = [p for p in prompts if str(p.get("id") or "") not in deleted_set]
                deleted = before - len(prompts)
                for pid in deleted_set:
                    by_id.pop(pid, None)

            for entry in raw_items:
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                raw_content_val = entry.get("content")
                if not isinstance(raw_content_val, str) or not raw_content_val.strip():
                    skipped += 1
                    continue
                if len(raw_content_val) > store.PROMPT_MAX_CHARS:
                    skipped += 1
                    continue

                content = raw_content_val
                raw_text = entry.get("raw_content")
                raw_text = raw_text if isinstance(raw_text, str) and raw_text.strip() else content
                polished_text = entry.get("polished_content")
                polished_text = polished_text if isinstance(polished_text, str) else ""
                group_id = str(entry.get("group_id") or "").strip()
                if group_id and group_id not in known_groups:
                    group_id = store.UNGROUPED_ID
                favorite = bool(entry.get("favorite", False))
                entry_id = str(entry.get("id") or "").strip()
                if entry_id and not re.fullmatch(r"[a-zA-Z0-9_-]{4,80}", entry_id):
                    entry_id = ""
                entry_created = str(entry.get("created_at") or "").strip() or now
                entry_updated = str(entry.get("updated_at") or "").strip() or entry_created

                existing = by_id.get(entry_id) if entry_id else None
                if existing is not None:
                    server_updated = str(existing.get("updated_at") or existing.get("created_at") or "")
                    # 客户端更新时间不早于服务端时覆盖更新，避免旧快照覆盖新编辑
                    if not server_updated or entry_updated >= server_updated:
                        existing["content"] = content
                        existing["raw_content"] = raw_text
                        existing["polished_content"] = polished_text
                        if "group_id" in entry:
                            existing["group_id"] = group_id
                        if "favorite" in entry:
                            existing["favorite"] = favorite
                        existing["updated_at"] = entry_updated
                        updated += 1
                    else:
                        skipped += 1
                    continue

                if not entry_id and (content, entry_created) in dedupe_keys:
                    skipped += 1
                    continue

                new_id = entry_id or f"prompt_{uuid.uuid4().hex[:12]}"
                new_item = {
                    "id": new_id,
                    "content": content,
                    "raw_content": raw_text,
                    "polished_content": polished_text,
                    "group_id": group_id,
                    "favorite": favorite,
                    "created_at": entry_created,
                    "updated_at": entry_updated,
                }
                prompts.append(new_item)
                by_id[new_id] = new_item
                dedupe_keys.add((content, entry_created))
                created += 1

            store._write_settings(data)

        self.prompts_last_error = None
        return JSONResponse(
            {
                "ok": True,
                "created": created,
                "updated": updated,
                "skipped": skipped,
                "deleted": deleted,
                "prompts": store._sorted_prompts(),
                "groups": store._group_list(),
                "server_time": store._now_iso(),
            },
            status_code=200,
            headers={"Cache-Control": "no-store", **_CORS_HEADERS},
        )


relay_service = LlmRelayService()
