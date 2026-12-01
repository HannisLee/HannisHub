"""终端任务完成监测与通知模块单元测试（使用临时配置，不读写线上文件）。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from server import terminal_notify


class TestOscParser(unittest.TestCase):
    def test_osc9_and_osc777_split_chunks(self) -> None:
        parser = terminal_notify.OscNotificationParser()
        # 模拟跨分块的 OSC 9 (BEL 结束) 与 OSC 777 (ST 结束)
        out = []
        out.extend(parser.feed(b"hello \x1b]9;Codex "))
        out.extend(parser.feed(b"\xe4\xbb\xbb\xe5\x8a\xa1\xe5\xae\x8c\xe6\x88\x90\x07"))
        out.extend(parser.feed(b"\x1b]777;notify;Claude;All tests passed\x1b\\"))
        # 进度条 OSC 9;4;... 必须忽略
        out.extend(parser.feed(b"\x1b]9;4;1;50\x07"))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0].source, "osc9")
        self.assertEqual(out[0].body, "Codex 任务完成")
        self.assertEqual(out[1].source, "osc777")
        self.assertEqual(out[1].title, "Claude")
        self.assertEqual(out[1].body, "All tests passed")

    def test_osc9_hhb64_multiline_reply(self) -> None:
        import base64
        parser = terminal_notify.OscNotificationParser()
        payload = {
            "tool": "agy",
            "event": "completed",
            "summary": "第一行 第二行",
            "detail": "第一行\n第二行\n第三行",
        }
        encoded = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        out = parser.feed(f"\x1b]9;hhb64:{encoded}\x07".encode("ascii"))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].tool, "agy")
        self.assertEqual(out[0].event, "completed")
        self.assertEqual(out[0].detail, "第一行\n第二行\n第三行")


class TestNotifySettingsAndDispatch(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.settings_file = Path(self._tmp.name) / "settings.json"
        self.settings_file.write_text(
            json.dumps({"auth": {"session_secret": "test-secret-key-123456"}}),
            encoding="utf-8",
        )
        self._old_env = os.environ.get("HANNISHUB_TERMINAL_SETTINGS_PATH")
        os.environ["HANNISHUB_TERMINAL_SETTINGS_PATH"] = str(self.settings_file)
        terminal_notify.notify_hub.clear_state()

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("HANNISHUB_TERMINAL_SETTINGS_PATH", None)
        else:
            os.environ["HANNISHUB_TERMINAL_SETTINGS_PATH"] = self._old_env
        terminal_notify.notify_hub.clear_state()
        self._tmp.cleanup()

    def test_save_and_load_config(self) -> None:
        saved = terminal_notify.save_notify_config({
            "enabled": True,
            "in_app_enabled": True,
            "desktop_enabled": False,
            "email_enabled": True,
            "email_to": "a@example.com, b@example.com\na@example.com",
            "cooldown_seconds": 45,
            "email_cooldown_seconds": 300,
        })
        self.assertEqual(saved["email_to"], ["a@example.com", "b@example.com"])
        self.assertEqual(saved["cooldown_seconds"], 45)
        self.assertEqual(saved["email_cooldown_seconds"], 300)
        loaded = terminal_notify.load_notify_config()
        self.assertEqual(loaded, saved)

    def test_hook_token_verify(self) -> None:
        token = terminal_notify.notify_hook_token()
        self.assertTrue(terminal_notify.verify_hook_token(f"Bearer {token}"))
        self.assertFalse(terminal_notify.verify_hook_token("Bearer wrong"))

    async def test_dispatch_and_cooldown(self) -> None:
        terminal_notify.save_notify_config({
            "enabled": True,
            "in_app_enabled": True,
            "desktop_enabled": True,
            "email_enabled": True,
            "email_to": ["user@example.com"],
            "cooldown_seconds": 60,
            "email_delay_minutes": 0,
            "email_cooldown_seconds": 120,
        })
        broadcasted: list[dict] = []

        async def fake_broadcaster(payload: dict) -> int:
            broadcasted.append(payload)
            return 2

        async def fake_resolver(sid: str) -> str | None:
            return "Codex-主线" if sid == "abc123" else None

        terminal_notify.notify_hub.configure(broadcaster=fake_broadcaster, session_resolver=fake_resolver)

        with patch.object(terminal_notify, "send_agently_email", new=AsyncMock(return_value={"ok": True, "error": ""})) as mock_mail:
            r1 = await terminal_notify.notify_hub.notify(session_id="abc123", tool="codex", event="completed", summary="构建完成")
            await asyncio.sleep(0.05)
            self.assertEqual(r1["session_title"], "Codex-主线")
            self.assertEqual(r1["in_app"], "sent:2")
            self.assertEqual(r1["email"], "sent")
            self.assertEqual(len(broadcasted), 1)
            mock_mail.assert_awaited_once()

            # 冷却期内同终端再次触发应被跳过
            r2 = await terminal_notify.notify_hub.notify(session_id="abc123", tool="codex", event="completed", summary="重复")
            await asyncio.sleep(0.05)
            self.assertEqual(r2["in_app"], "cooldown")
            self.assertEqual(r2["email"], "cooldown")

    async def test_delayed_email_cancelled_on_view(self) -> None:
        terminal_notify.save_notify_config({
            "enabled": True,
            "in_app_enabled": True,
            "desktop_enabled": True,
            "email_enabled": True,
            "email_to": ["user@example.com"],
            "cooldown_seconds": 0,
            "email_delay_minutes": 30,
            "email_cooldown_seconds": 180,
        })
        terminal_notify.notify_hub.configure(broadcaster=AsyncMock(return_value=1))

        with patch.object(terminal_notify, "send_agently_email", new=AsyncMock(return_value={"ok": True, "error": ""})) as mock_mail:
            r1 = await terminal_notify.notify_hub.notify(session_id="longrun1", tool="claude", event="completed", summary="训练完成")
            self.assertEqual(r1["in_app"], "sent:1")
            self.assertEqual(r1["email"], "pending:30m")

            # 用户在延迟期内查看或输入，自动取消待发邮件
            cancelled = terminal_notify.notify_hub.mark_viewed("longrun1")
            self.assertEqual(cancelled, 1)
            await asyncio.sleep(0.02)
            self.assertEqual(r1["email"], "cancelled_viewed")
            mock_mail.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
