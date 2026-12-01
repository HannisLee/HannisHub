"""终端任务完成监测与通知分发（站内/桌面提醒 + Agent Mail CLI 邮件）。"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
from typing import Any, Awaitable, Callable

from fastapi import HTTPException

from server.terminal_backend import settings_path

DEFAULT_NOTIFY_CONFIG: dict[str, Any] = {
    "enabled": True,
    "in_app_enabled": True,
    "desktop_enabled": True,
    "email_enabled": False,
    "email_to": [],
    "cooldown_seconds": 30,
    "email_delay_minutes": 30,
    "email_cooldown_seconds": 180,
    "agently_cli_path": "",
}

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SETTINGS_LOCK = threading.Lock()
_MAX_OSC_BUFFER = 16384
_MAX_DETAIL_CHARS = 4000
_MAX_HISTORY = 30
_MAX_RECIPIENTS = 20

# 通知派发回调，由 Hub 启动时注入，用于复用在线 WebSocket 广播
OnlineBroadcaster = Callable[[dict[str, Any]], Awaitable[int]]
SessionResolver = Callable[[str], Awaitable[str | None]]
SessionActivityResolver = Callable[[str], Awaitable[tuple[bool, float | None]]]


def notify_hook_token() -> str:
    """派生仅用于本机 Hook 上报的专用密钥，不向前端暴露。"""
    data = json.loads(settings_path().read_text(encoding="utf-8"))
    secret = str(data.get("auth", {}).get("session_secret") or "")
    if not secret:
        raise RuntimeError("请先初始化 Hub 登录配置")
    return hmac.new(secret.encode(), b"hannishub-terminal-notify-v1", hashlib.sha256).hexdigest()


def verify_hook_token(authorization: str) -> bool:
    """校验本机 Hook 上报的 Bearer 密钥。"""
    try:
        expected = f"Bearer {notify_hook_token()}"
    except Exception:
        return False
    return hmac.compare_digest(authorization or "", expected)


def _read_settings_file() -> dict[str, Any]:
    path = settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_settings_file(data: dict[str, Any]) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _normalize_recipients(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = re.split(r"[\s,;，；]+", raw.strip())
    elif isinstance(raw, list):
        items = [str(item).strip() for item in raw]
    else:
        raise HTTPException(status_code=400, detail="收件邮箱格式不正确")
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        lower = item.lower()
        if not _EMAIL_RE.match(item):
            raise HTTPException(status_code=400, detail=f"邮箱地址格式无效：{item}")
        if lower not in seen:
            seen.add(lower)
            result.append(item)
        if len(result) > _MAX_RECIPIENTS:
            raise HTTPException(status_code=400, detail=f"最多配置 {_MAX_RECIPIENTS} 个收件邮箱")
    return result


def load_notify_config() -> dict[str, Any]:
    """读取 settings.json 中的 terminal_notify 配置段。"""
    with _SETTINGS_LOCK:
        raw = _read_settings_file().get("terminal_notify")
    config = dict(DEFAULT_NOTIFY_CONFIG)
    if isinstance(raw, dict):
        config["enabled"] = bool(raw.get("enabled", config["enabled"]))
        config["in_app_enabled"] = bool(raw.get("in_app_enabled", config["in_app_enabled"]))
        config["desktop_enabled"] = bool(raw.get("desktop_enabled", config["desktop_enabled"]))
        config["email_enabled"] = bool(raw.get("email_enabled", config["email_enabled"]))
        try:
            config["email_to"] = _normalize_recipients(raw.get("email_to", []))
        except HTTPException:
            config["email_to"] = []
        try:
            config["cooldown_seconds"] = max(0, min(3600, int(raw.get("cooldown_seconds", config["cooldown_seconds"]))))
        except (TypeError, ValueError):
            pass
        try:
            config["email_delay_minutes"] = max(0, min(1440, int(raw.get("email_delay_minutes", config["email_delay_minutes"]))))
        except (TypeError, ValueError):
            pass
        try:
            config["email_cooldown_seconds"] = max(0, min(86400, int(raw.get("email_cooldown_seconds", config["email_cooldown_seconds"]))))
        except (TypeError, ValueError):
            pass
        cli_path = raw.get("agently_cli_path")
        config["agently_cli_path"] = str(cli_path).strip() if isinstance(cli_path, str) else ""
    return config


def save_notify_config(patch: dict[str, Any]) -> dict[str, Any]:
    """更新并原子保存 terminal_notify 配置段。"""
    if not isinstance(patch, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    current = load_notify_config()
    updated = dict(current)

    for bool_key in ("enabled", "in_app_enabled", "desktop_enabled", "email_enabled"):
        if bool_key in patch:
            updated[bool_key] = bool(patch[bool_key])

    if "email_to" in patch:
        updated["email_to"] = _normalize_recipients(patch["email_to"])

    if "cooldown_seconds" in patch:
        try:
            value = int(patch["cooldown_seconds"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="站内冷却时间必须是整数") from exc
        if not 0 <= value <= 3600:
            raise HTTPException(status_code=400, detail="站内冷却时间需在 0 到 3600 秒之间")
        updated["cooldown_seconds"] = value

    if "email_delay_minutes" in patch:
        try:
            value = int(patch["email_delay_minutes"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="邮件延迟时间必须是整数") from exc
        if not 0 <= value <= 1440:
            raise HTTPException(status_code=400, detail="邮件延迟时间需在 0 到 1440 分钟之间")
        updated["email_delay_minutes"] = value

    if "email_cooldown_seconds" in patch:
        try:
            value = int(patch["email_cooldown_seconds"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="邮件冷却时间必须是整数") from exc
        if not 0 <= value <= 86400:
            raise HTTPException(status_code=400, detail="邮件冷却时间需在 0 到 86400 秒之间")
        updated["email_cooldown_seconds"] = value

    if "agently_cli_path" in patch:
        cli_path = patch["agently_cli_path"]
        if cli_path is None:
            updated["agently_cli_path"] = ""
        elif isinstance(cli_path, str):
            updated["agently_cli_path"] = cli_path.strip()
        else:
            raise HTTPException(status_code=400, detail="agently_cli_path 必须是字符串")

    with _SETTINGS_LOCK:
        full = _read_settings_file()
        full["terminal_notify"] = updated
        _write_settings_file(full)
    return updated


def resolve_agently_cli(configured_path: str = "") -> str | None:
    """查找本机 agently-cli 可执行文件路径，兼容 systemd 无 nvm PATH 的环境。"""
    candidates: list[Path] = []
    if configured_path:
        candidates.append(Path(configured_path).expanduser())
    from_path = shutil.which("agently-cli")
    if from_path:
        candidates.append(Path(from_path))

    # 扫描 nvm 安装目录，优先使用最新 Node 版本下的 agently-cli
    nvm_root = Path.home() / ".nvm" / "versions" / "node"
    if nvm_root.is_dir():
        versions = sorted(nvm_root.iterdir(), key=lambda p: p.name, reverse=True)
        for ver in versions:
            candidates.append(ver / "bin" / "agently-cli")

    candidates.extend([
        Path.home() / ".local" / "bin" / "agently-cli",
        Path("/usr/local/bin/agently-cli"),
        Path("/usr/bin/agently-cli"),
    ])

    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def _cli_subprocess_env(binary: str) -> dict[str, str]:
    """构造调用 agently-cli 时的环境变量：
    1. 确保同目录下的 node 在 PATH 中（兼容 systemd 环境）；
    2. 若本机凭证存放在 agents/antigravity 且无 default 凭证，自动注入 ANTIGRAVITY_AGENT=1。
    """
    env = dict(os.environ)
    bin_dir = str(Path(binary).resolve().parent)
    old_path = env.get("PATH", "")
    parts = [bin_dir] + ([old_path] if old_path else [])
    env["PATH"] = os.pathsep.join(parts)

    agents_dir = Path.home() / ".agently-cli" / "agents"
    if (
        "ANTIGRAVITY_AGENT" not in env
        and (agents_dir / "antigravity").is_dir()
        and not (agents_dir / "default").is_dir()
    ):
        env["ANTIGRAVITY_AGENT"] = "1"
    return env


def _extract_json_block(text: str) -> dict[str, Any] | None:
    """从 agently-cli 标准输出中提取第一个 JSON 对象（忽略尾部的 tip 行）。"""
    start = text.find("{")
    if start < 0:
        return None
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(text[start:])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


async def _run_agently(args: list[str], configured_path: str = "", timeout: float = 20.0) -> tuple[int, str, str, str | None]:
    binary = resolve_agently_cli(configured_path)
    if not binary:
        return -1, "", "未找到 agently-cli，请确认已安装或在全局设置中填写其路径", None
    try:
        proc = await asyncio.create_subprocess_exec(
            binary,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_cli_subprocess_env(binary),
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        return -1, "", "调用 agently-cli 超时", binary
    except OSError as exc:
        return -1, "", f"启动 agently-cli 失败：{exc}", binary
    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
        binary,
    )


async def check_agently_status(configured_path: str = "") -> dict[str, Any]:
    """查询 Agent Mail CLI 可用状态、授权邮箱与每日发信配额。"""
    code, stdout, stderr, binary = await _run_agently(["+me"], configured_path=configured_path, timeout=15.0)
    if code != 0 or not binary:
        return {
            "available": False,
            "binary": binary or "",
            "email": "",
            "daily_send_quota": None,
            "error": (stderr or stdout or "agently-cli 未就绪").strip()[:240],
        }
    parsed = _extract_json_block(stdout)
    if not parsed or not parsed.get("ok"):
        return {
            "available": False,
            "binary": binary,
            "email": "",
            "daily_send_quota": None,
            "error": (stderr or stdout or "agently-cli 未完成授权").strip()[:240],
        }
    data = parsed.get("data") or {}
    aliases = data.get("aliases") or []
    primary = next((item for item in aliases if isinstance(item, dict) and item.get("is_primary")), None)
    if not primary and aliases and isinstance(aliases[0], dict):
        primary = aliases[0]
    email = str(primary.get("email") or "") if isinstance(primary, dict) else ""
    rate_limits = data.get("rate_limits") or {}
    quota = rate_limits.get("daily_send_quota") if isinstance(rate_limits, dict) else None
    return {
        "available": bool(email),
        "binary": binary,
        "email": email,
        "daily_send_quota": quota,
        "error": "" if email else "已登录但未获取到主邮箱地址",
    }


async def send_agently_email(
    recipients: list[str],
    subject: str,
    body: str,
    configured_path: str = "",
) -> dict[str, Any]:
    """通过 agently-cli 发送提醒邮件，自动处理确认流程。"""
    if not recipients:
        return {"ok": False, "error": "尚未配置收件邮箱"}
    base_args = ["message", "+send"]
    for addr in recipients:
        base_args.extend(["--to", addr])
    base_args.extend(["--subject", subject[:300], "--body", body[:8000]])

    # 优先使用 --confirmed 一步发送
    code, stdout, stderr, _ = await _run_agently(base_args + ["--confirmed"], configured_path=configured_path, timeout=25.0)
    parsed = _extract_json_block(stdout)
    if code == 0 and parsed and parsed.get("ok"):
        data = parsed.get("data") or {}
        if data.get("confirmation_required") and data.get("confirmation_token"):
            token = str(data["confirmation_token"])
            code2, stdout2, stderr2, _ = await _run_agently(
                base_args + ["--confirmation-token", token],
                configured_path=configured_path,
                timeout=25.0,
            )
            parsed2 = _extract_json_block(stdout2)
            if code2 == 0 and parsed2 and parsed2.get("ok"):
                return {"ok": True, "error": ""}
            return {"ok": False, "error": (stderr2 or stdout2 or "邮件确认发送失败").strip()[:240]}
        return {"ok": True, "error": ""}

    return {"ok": False, "error": (stderr or stdout or "发送邮件失败").strip()[:240]}


# ---------- 终端 OSC 通知序列解析（支持远端 SSH 穿透） ----------

@dataclass(frozen=True)
class OscNotification:
    title: str
    body: str
    source: str
    tool: str = "osc"
    event: str = "completed"
    detail: str = ""


def _clean_text(value: str, limit: int = 240) -> str:
    cleaned = _CONTROL_RE.sub("", value or "").strip()
    return " ".join(cleaned.split())[:limit]


def _clean_multiline(value: str, limit: int = _MAX_DETAIL_CHARS) -> str:
    """保留换行与段落结构的清理函数，用于邮件正文中的 Agent 最后一段回复。"""
    if not value:
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
    if len(text) > limit:
        return text[:limit].rstrip() + "\n…（内容较长，已截断）"
    return text


class OscNotificationParser:
    """从 PTY 字节流中流式提取 OSC 9 / OSC 777 / OSC 99 通知序列。"""

    def __init__(self) -> None:
        self._state = "normal"  # normal | esc | osc | osc_esc
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[OscNotification]:
        events: list[OscNotification] = []
        for byte in data:
            if self._state == "normal":
                if byte == 0x1B:
                    self._state = "esc"
            elif self._state == "esc":
                if byte == 0x5D:  # ']'
                    self._state = "osc"
                    self._buf.clear()
                elif byte == 0x1B:
                    self._state = "esc"
                else:
                    self._state = "normal"
            elif self._state == "osc":
                if byte == 0x07:  # BEL 终止
                    item = self._parse_osc()
                    if item:
                        events.append(item)
                    self._buf.clear()
                    self._state = "normal"
                elif byte == 0x1B:
                    self._state = "osc_esc"
                else:
                    if len(self._buf) < _MAX_OSC_BUFFER:
                        self._buf.append(byte)
                    else:
                        self._buf.clear()
                        self._state = "normal"
            elif self._state == "osc_esc":
                if byte == 0x5C:  # '\' -> ST 终止
                    item = self._parse_osc()
                    if item:
                        events.append(item)
                    self._buf.clear()
                    self._state = "normal"
                elif byte == 0x5D:
                    self._buf.clear()
                    self._state = "osc"
                else:
                    self._buf.clear()
                    self._state = "normal"
        return events

    def _parse_osc(self) -> OscNotification | None:
        text = self._buf.decode("utf-8", errors="ignore")
        if not text:
            return None
        if text.startswith("9;"):
            payload = text[2:]
            # OSC 9;4;... 是 ConEmu / Windows Terminal 进度条协议，非任务完成通知
            if payload.startswith("4;"):
                return None
            # HannisHub 远端 SSH 扩展格式：OSC 9;hhb64:<base64_json>（支持完整多行回复、tool、event）
            if payload.startswith("hhb64:"):
                try:
                    raw_json = base64.b64decode(payload[6:].encode("ascii"), validate=False).decode("utf-8", errors="replace")
                    obj = json.loads(raw_json)
                    if isinstance(obj, dict):
                        tool = _clean_text(str(obj.get("tool") or "osc"), limit=32).lower() or "osc"
                        event = "attention" if str(obj.get("event") or "").lower() == "attention" else "completed"
                        detail = _clean_multiline(str(obj.get("detail") or ""))
                        summary = _clean_text(str(obj.get("summary") or detail or ""), limit=240)
                        if not summary and not detail:
                            return None
                        return OscNotification(
                            title=_clean_text(str(obj.get("title") or ""), limit=80),
                            body=summary,
                            source="osc9-hh",
                            tool=tool,
                            event=event,
                            detail=detail,
                        )
                except Exception:
                    return None
            body = _clean_text(payload)
            if not body:
                return None
            return OscNotification(title="", body=body, source="osc9")

        if text.startswith("777;notify;"):
            rest = text[len("777;notify;"):]
            title, sep, body = rest.partition(";")
            clean_title = _clean_text(title, limit=80)
            clean_body = _clean_text(body if sep else title)
            if not clean_body:
                return None
            return OscNotification(title=clean_title, body=clean_body, source="osc777")

        if text.startswith("99;"):
            rest = text[3:]
            meta, sep, payload = rest.partition(";")
            if not sep:
                return None
            # Kitty OSC 99：只消费带正文的通知块，忽略纯元数据或关闭指令
            if "p=title" in meta:
                return None
            body = _clean_text(payload)
            if not body:
                return None
            return OscNotification(title="", body=body, source="osc99")

        return None


# ---------- 事件分发与冷却去重 ----------

TOOL_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex",
    "agy": "Agy",
    "osc": "终端信号",
    "shell": "终端命令",
    "test": "测试",
}

EVENT_LABELS = {
    "completed": "任务已完成",
    "attention": "需要你的确认",
}


class TerminalNotifyHub:
    """统一管理终端任务通知的去重、在线广播、延迟补发邮件与历史记录。"""

    def __init__(self) -> None:
        self._history: deque[dict[str, Any]] = deque(maxlen=_MAX_HISTORY)
        self._last_in_app: dict[str, float] = {}
        self._last_email: dict[str, float] = {}
        self._broadcaster: OnlineBroadcaster | None = None
        self._session_resolver: SessionResolver | None = None
        self._session_activity_resolver: SessionActivityResolver | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        # key -> (延迟发信任务, 对应历史记录)
        self._pending_emails: dict[str, tuple[asyncio.Task[Any], dict[str, Any]]] = {}

    def configure(
        self,
        *,
        broadcaster: OnlineBroadcaster | None = None,
        session_resolver: SessionResolver | None = None,
        session_activity_resolver: SessionActivityResolver | None = None,
    ) -> None:
        if broadcaster is not None:
            self._broadcaster = broadcaster
        if session_resolver is not None:
            self._session_resolver = session_resolver
        if session_activity_resolver is not None:
            self._session_activity_resolver = session_activity_resolver

    def history(self) -> list[dict[str, Any]]:
        return list(self._history)

    def mark_viewed(self, session_id: str) -> int:
        """用户查看或操作了指定终端时，取消其尚未发出的延迟提醒邮件。"""
        clean_sid = str(session_id or "").strip()
        if not clean_sid:
            return 0
        keys = list(self._pending_emails.keys()) if clean_sid == "*" else ([clean_sid] if clean_sid in self._pending_emails else [])
        cancelled = 0
        for key in keys:
            item = self._pending_emails.pop(key, None)
            if not item:
                continue
            task, record = item
            if not task.done():
                task.cancel()
            if str(record.get("email") or "").startswith("pending"):
                record["email"] = "cancelled_viewed"
                cancelled += 1
        return cancelled

    def clear_state(self) -> None:
        """仅供测试重置内存状态。"""
        for task, _ in list(self._pending_emails.values()):
            if not task.done():
                task.cancel()
        self._pending_emails.clear()
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        self._bg_tasks.clear()
        self._history.clear()
        self._last_in_app.clear()
        self._last_email.clear()

    async def notify(
        self,
        *,
        session_id: str = "",
        session_title: str = "",
        tool: str = "shell",
        event: str = "completed",
        summary: str = "",
        detail: str = "",
        cwd: str = "",
        source: str = "hook",
        force: bool = False,
        channels: set[str] | None = None,
    ) -> dict[str, Any]:
        config = load_notify_config()
        now = time.time()
        clean_sid = str(session_id or "").strip()[:32]
        clean_tool = str(tool or "shell").strip().lower()[:32]
        clean_event = "attention" if str(event or "").strip().lower() == "attention" else "completed"
        clean_detail = _clean_multiline(detail)
        clean_summary = _clean_text(summary or clean_detail, limit=260)
        clean_cwd = _clean_text(cwd, limit=200)

        resolved_title = _clean_text(session_title, limit=80)
        if not resolved_title and clean_sid and self._session_resolver:
            try:
                fetched = await self._session_resolver(clean_sid)
                if fetched:
                    resolved_title = _clean_text(fetched, limit=80)
            except Exception:
                pass
        if not resolved_title:
            if clean_cwd:
                resolved_title = Path(clean_cwd).name or clean_cwd
            elif clean_sid:
                resolved_title = f"终端 {clean_sid[:6]}"
            else:
                resolved_title = "服务器终端"

        tool_label = TOOL_LABELS.get(clean_tool, clean_tool or "终端")
        event_label = EVENT_LABELS.get(clean_event, "任务已完成")
        display_title = f"{resolved_title} · {tool_label} {event_label}"
        display_body = clean_summary or (f"工作目录：{clean_cwd}" if clean_cwd else f"终端「{resolved_title}」{event_label}")

        record: dict[str, Any] = {
            "id": secrets.token_hex(16),
            "at": now,
            "session_id": clean_sid,
            "session_title": resolved_title,
            "tool": clean_tool,
            "tool_label": tool_label,
            "event": clean_event,
            "event_label": event_label,
            "title": display_title,
            "summary": display_body,
            "cwd": clean_cwd,
            "source": source,
            "in_app": "skipped",
            "email": "skipped",
            "email_error": "",
        }

        if not force and not config["enabled"]:
            record["in_app"] = "disabled"
            record["email"] = "disabled"
            self._history.appendleft(record)
            return record

        dedupe_key = clean_sid or clean_cwd or resolved_title
        want_in_app = (channels is None or "in_app" in channels) and (force or config["in_app_enabled"] or config["desktop_enabled"])
        want_email = (channels is None or "email" in channels) and (force or config["email_enabled"])

        # 1. 站内与桌面提醒
        if want_in_app:
            cooldown = 0 if force else int(config["cooldown_seconds"])
            last_sent = self._last_in_app.get(dedupe_key, 0.0)
            if not force and cooldown > 0 and now - last_sent < cooldown:
                record["in_app"] = "cooldown"
            else:
                self._last_in_app[dedupe_key] = now
                payload = {
                    "type": "terminal-task",
                    "id": record["id"],
                    "session_id": clean_sid,
                    "session_title": resolved_title,
                    "tool": clean_tool,
                    "tool_label": tool_label,
                    "event": clean_event,
                    "event_label": event_label,
                    "title": display_title,
                    "body": display_body,
                    "desktop": bool(force or config["desktop_enabled"]),
                    "in_app": bool(force or config["in_app_enabled"]),
                }
                if self._broadcaster:
                    count = await self._broadcaster(payload)
                    record["in_app"] = f"sent:{count}"
                else:
                    record["in_app"] = "no_broadcaster"
        else:
            record["in_app"] = "disabled"

        # 2. Agent Mail CLI 邮件提醒（默认延迟等待，期间用户查看/操作该终端则自动取消）
        if want_email:
            recipients = list(config["email_to"])
            if not recipients:
                record["email"] = "no_recipients"
                record["email_error"] = "未配置收件邮箱"
            else:
                delay_minutes = 0 if force else int(config["email_delay_minutes"])
                delay_seconds = 0.0 if force else float(delay_minutes * 60)
                subject = f"[HannisHub] {display_title}"
                time_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
                body_lines = [
                    f"终端名称：{resolved_title}",
                    f"工具来源：{tool_label}",
                    f"事件状态：{event_label}",
                    f"完成时间：{time_str}",
                ]
                if not force and delay_minutes > 0:
                    body_lines.append(f"未查看时长：超过 {delay_minutes} 分钟（期间未在终端操作或查看）")
                if clean_cwd:
                    body_lines.append(f"工作目录：{clean_cwd}")
                if clean_sid:
                    body_lines.append(f"终端会话：{clean_sid}")
                body_lines.append("")
                if clean_detail:
                    body_lines.append("--- Agent 最后一段回复 ---")
                    body_lines.append(clean_detail)
                else:
                    body_lines.append(f"摘要信息：{display_body}")
                body_text = "\n".join(body_lines)

                if force:
                    # 测试模式直接发送并返回结果
                    result = await send_agently_email(
                        recipients, subject, body_text, configured_path=config["agently_cli_path"],
                    )
                    record["email"] = "sent" if result["ok"] else "failed"
                    record["email_error"] = result["error"]
                else:
                    # 同一终端若有尚未发出的旧延迟邮件，取消旧定时器并合并为最新事件
                    existing = self._pending_emails.pop(dedupe_key, None)
                    if existing:
                        old_task, old_record = existing
                        if not old_task.done():
                            old_task.cancel()
                        if str(old_record.get("email") or "").startswith("pending"):
                            old_record["email"] = "superseded"

                    record["email"] = f"pending:{delay_minutes}m" if delay_minutes > 0 else "queued"
                    task = asyncio.create_task(
                        self._deliver_email_delayed(
                            dedupe_key=dedupe_key,
                            session_id=clean_sid,
                            record=record,
                            delay_seconds=delay_seconds,
                            subject=subject,
                            body=body_text,
                        )
                    )
                    self._pending_emails[dedupe_key] = (task, record)
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
        else:
            record["email"] = "disabled"

        self._history.appendleft(record)
        return record

    async def _deliver_email_delayed(
        self,
        *,
        dedupe_key: str,
        session_id: str,
        record: dict[str, Any],
        delay_seconds: float,
        subject: str,
        body: str,
    ) -> None:
        try:
            if delay_seconds > 0:
                await asyncio.sleep(delay_seconds)

            # 已被新事件替换或已被 mark_viewed 取消则直接退出
            current = self._pending_emails.get(dedupe_key)
            if current and current[1] is record:
                self._pending_emails.pop(dedupe_key, None)
            elif current is not None:
                return

            config = load_notify_config()
            if not config["enabled"] or not config["email_enabled"]:
                record["email"] = "disabled"
                return
            recipients = list(config["email_to"])
            if not recipients:
                record["email"] = "no_recipients"
                record["email_error"] = "未配置收件邮箱"
                return

            # 到期前复核终端会话活动：若会话已被用户关闭，或完成之后又有新的操作记录，自动取消发信
            if session_id and self._session_activity_resolver:
                try:
                    exists, last_active = await self._session_activity_resolver(session_id)
                    if not exists or (last_active is not None and last_active > float(record["at"]) + 2.0):
                        record["email"] = "cancelled_viewed"
                        return
                except Exception:
                    pass

            # 实际发送前再检查邮件冷却
            now = time.time()
            email_cooldown = int(config["email_cooldown_seconds"])
            last_email = self._last_email.get(dedupe_key, 0.0)
            if email_cooldown > 0 and now - last_email < email_cooldown:
                record["email"] = "cooldown"
                return

            self._last_email[dedupe_key] = now
            record["email"] = "queued"
            result = await send_agently_email(
                recipients, subject, body, configured_path=config["agently_cli_path"],
            )
            record["email"] = "sent" if result["ok"] else "failed"
            record["email_error"] = result["error"]
        except asyncio.CancelledError:
            if str(record.get("email") or "").startswith("pending"):
                record["email"] = "cancelled_viewed"
            raise
        except Exception as exc:
            record["email"] = "failed"
            record["email_error"] = str(exc)[:240]


notify_hub = TerminalNotifyHub()
