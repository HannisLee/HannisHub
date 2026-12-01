#!/usr/bin/env python3
"""HannisHub 终端任务完成本机 Hook 上报脚本（仅使用 Python 标准库）。

支持四种调用方式：
1. Claude Code Stop / Notification hook（通过 stdin 传入 JSON）
2. Codex notify 配置（通过命令行最后一个 JSON 参数传入）
3. Agy (Antigravity CLI) Stop hook（通过 stdin 传入 JSON，并按契约输出 {"decision":"allow"}）
4. 自定义命令直接调用（--tool / --event / --summary）
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import urllib.request

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = ROOT_DIR / "settings.json"
DEFAULT_HUB_URL = "http://127.0.0.1:8081"
MAX_DETAIL_CHARS = 3500


def _load_token(settings_file: Path) -> str:
    data = json.loads(settings_file.read_text(encoding="utf-8"))
    secret = str(data.get("auth", {}).get("session_secret") or "")
    if not secret:
        raise RuntimeError("missing session_secret")
    return hmac.new(secret.encode(), b"hannishub-terminal-notify-v1", hashlib.sha256).hexdigest()


def _parse_stdin_json() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _read_agy_last_reply(transcript_path: str) -> str:
    """从 Agy 的 transcript.jsonl 倒序提取最后一段 MODEL 回复正文。"""
    if not transcript_path:
        return ""
    path = Path(transcript_path).expanduser()
    if not path.is_file():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines[-200:]):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("type") == "PLANNER_RESPONSE":
            content = str(obj.get("content") or "").strip()
            if content:
                return content[:MAX_DETAIL_CHARS]
    return ""


def _extract_fields(tool: str, payload: dict) -> tuple[bool, str, str, str, str]:
    """返回 (should_notify, event, summary, detail, cwd)。"""
    event = ""
    detail = ""
    cwd = str(payload.get("cwd") or "")

    if tool == "claude":
        hook_name = str(payload.get("hook_event_name") or "").lower()
        if hook_name == "notification":
            event = "attention"
        elif hook_name == "stop":
            event = "completed"
        detail = str(
            payload.get("last_assistant_message")
            or payload.get("message")
            or payload.get("title")
            or ""
        ).strip()
    elif tool == "codex":
        kind = str(payload.get("type") or "").lower()
        if "approval" in kind or "input" in kind or "question" in kind:
            event = "attention"
        else:
            event = "completed"
        detail = str(
            payload.get("last-assistant-message")
            or payload.get("last_assistant_message")
            or payload.get("message")
            or ""
        ).strip()
    elif tool == "agy":
        reason = str(payload.get("terminationReason") or "").upper()
        if reason == "USER_CANCELED" or payload.get("fullyIdle") is False:
            return False, "completed", "", "", cwd
        event = "completed"
        transcript = str(payload.get("transcriptPath") or "")
        detail = _read_agy_last_reply(transcript)
        if not detail and payload.get("error"):
            detail = f"执行结束（错误）：{payload.get('error')}"
    else:
        detail = str(payload.get("detail") or payload.get("summary") or payload.get("message") or "").strip()

    detail = detail[:MAX_DETAIL_CHARS]
    summary = " ".join(detail.split())[:220]
    return True, event, summary, detail, cwd


def main() -> int:
    parser = argparse.ArgumentParser(description="上报终端任务完成事件到 HannisHub")
    parser.add_argument("--tool", default="shell", help="工具名：claude / codex / agy / shell")
    parser.add_argument("--event", default="", help="事件类型：completed / attention")
    parser.add_argument("--summary", default="", help="可选摘要文本")
    parser.add_argument("--session-id", default="", help="显式指定终端会话 ID")
    parser.add_argument("extra", nargs="*", help="Codex 等工具传入的附加 JSON 参数")
    args = parser.parse_args()

    tool = args.tool.lower()
    try:
        payload: dict = {}
        if args.extra:
            for item in reversed(args.extra):
                if item.strip().startswith("{"):
                    try:
                        parsed = json.loads(item)
                        if isinstance(parsed, dict):
                            payload = parsed
                            break
                    except Exception:
                        pass
        if not payload:
            payload = _parse_stdin_json()

        should_notify, inferred_event, inferred_summary, inferred_detail, inferred_cwd = _extract_fields(tool, payload)
        if should_notify:
            event = args.event or inferred_event or "completed"
            summary = args.summary or inferred_summary
            detail = inferred_detail or args.summary
            cwd = inferred_cwd or os.getcwd()
            session_id = args.session_id or os.environ.get("HANNISHUB_TERMINAL", "")

            settings_file = Path(os.environ.get("HANNISHUB_TERMINAL_SETTINGS_PATH", str(DEFAULT_SETTINGS))).expanduser()
            hub_url = os.environ.get("HANNISHUB_HUB_URL", DEFAULT_HUB_URL).rstrip("/")

            token = _load_token(settings_file)
            body = json.dumps(
                {
                    "session_id": session_id,
                    "tool": tool,
                    "event": event,
                    "summary": summary,
                    "detail": detail,
                    "cwd": cwd,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{hub_url}/api/terminal/notify/hook",
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
                method="POST",
            )
            # 禁用环境代理，避免本机回环请求误走 HTTP_PROXY
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=3):
                pass
    except Exception:
        # 绝不因通知失败影响主 CLI 工具的执行
        pass
    finally:
        # Agy Stop Hook 契约要求 stdout 返回合法 JSON
        if tool == "agy":
            sys.stdout.write('{"decision": "allow"}\n')
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
