"""用假的 ssh 和临时家目录验证 Claude 对话的采集、状态、归档与发送。"""

import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from core import database
from server import claude_sessions as claude
from tests import claude_fake as fake


class ClaudeSessionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "ISLAB-38"
        path = f"{fake.prepare(self.root)}:{os.environ['PATH']}"
        store = claude.Store()
        for mock in (patch.dict(os.environ, {"HANNISHUB_DB_PATH": str(self.root / "test.db"), "PATH": path,
                                             "FAKE_CLAUDE_SECONDS": "2.5"}),
                     patch.object(claude, "store", store)):
            mock.start()
            self.addCleanup(mock.stop)
        self.store = store
        self.addCleanup(setattr, database, "_initialized_path", None)

    def by_id(self):
        return {item["id"]: item for item in claude.snapshot()["sessions"]}

    def events(self, sid, **kwargs):
        return claude.session_events(sid, **kwargs)

    def wait(self, sid, status):
        for _ in range(60):
            self.store.sync()
            if self.by_id().get(sid, {}).get("status") == status:
                return self.by_id()[sid]
            time.sleep(0.1)
        self.fail(f"状态未变为 {status}：{self.by_id().get(sid)}")

    def test_tree_status_and_content(self):
        ids = fake.seed(self.root)
        self.assertFalse(self.store.sync())
        items = self.by_id()
        self.assertEqual(items[ids["root"]]["title"], "训练检查")
        self.assertEqual((items[ids["fork"]]["parent"], items[ids["fork"]]["relation"]), (ids["root"], "fork"))
        self.assertEqual([items[ids[k]]["status"] for k in ("root", "live", "dead")], ["done", "running", "interrupted"])
        self.assertEqual(items[ids["live"]]["host"], "38")
        self.assertEqual([e["k"] for e in self.events(ids["root"])["events"]], ["user", "text", "tool", "result"])

    def test_incremental_rewrite_and_partial_line(self):
        sid = str(uuid.uuid4())
        path = fake.write_session(self.home, sid, [fake.record("user", "一", "2026-12-01T10:00:00Z")])
        self.store.sync()
        end = self.events(sid)["end"]
        line = json.dumps(fake.record("user", "二", "2026-12-01T10:00:01Z"))
        with path.open("a") as handle:
            handle.write(line[:40])
        self.store.sync()
        self.assertEqual(self.events(sid, after=end)["events"], [])
        with path.open("a") as handle:
            handle.write(line[40:] + "\n")
        self.store.sync()
        self.assertEqual([e["x"] for e in self.events(sid, after=end)["events"]], ["二"])
        claude.archive_session(sid, claude.Archive(archived=True))
        fake.write_session(self.home, sid, [fake.record("user", t, "2026-12-01T10:00:00Z") for t in ("改写后甲", "改写后乙", "改写后丙")])
        self.store.sync()
        page = self.events(sid)
        self.assertEqual(([e["x"] for e in page["events"]], page["revision"]), (["改写后甲", "改写后乙", "改写后丙"], 1))
        self.assertTrue(self.by_id()[sid]["archived"])

    def test_paging_covers_everything_once(self):
        ids = fake.seed(self.root)
        self.store.sync()
        page = self.events(ids["long"])
        texts = [e["x"] for e in page["events"]]
        self.assertEqual(len(texts), claude.PAGE_EVENTS)
        while page["start"]:
            page = self.events(ids["long"], before=page["start"])
            texts = [e["x"] for e in page["events"]] + texts
        self.assertEqual(texts, [f"第 {i} 条消息" for i in range(450)])

    def test_history_survives_and_archive_covers_children(self):
        ids = fake.seed(self.root)
        self.store.sync()
        self.assertEqual(set(claude.archive_session(ids["root"], claude.Archive(archived=True))["ids"]), {ids["root"], ids["fork"]})
        for path in (self.home / ".claude/projects").glob("*/*.jsonl"):
            path.unlink()
        self.store.sync()
        self.assertEqual(len(self.by_id()), 5)
        with self.assertRaises(HTTPException) as caught:
            claude.send_message(claude.Message(prompt="继续", host="38", session=ids["root"]))
        self.assertIn("已被清理", caught.exception.detail)

    def test_host_failover(self):
        ids = fake.seed(self.root)
        self.store.sync()
        (self.root / "ISLAB-38.down").touch()
        fake.write_session(self.root / "ISLAB-40", ids["root"], [], mode="a")
        self.store.sync()
        self.assertIn("refused", claude.snapshot()["hosts"][0]["error"])
        self.assertEqual(self.by_id()[ids["live"]]["status"], "running")  # 断线时保留最后已知状态

    def test_send_resume_fork_and_stop(self):
        ids = fake.seed(self.root)
        self.store.sync()
        work = self.root / "目录 带空格"
        work.mkdir()
        tricky = "多行\n$(touch pwned) '\"` 引号"
        sid = claude.send_message(claude.Message(prompt=tricky, host="38", cwd=str(work)))["id"]
        running = self.wait(sid, "running")
        self.assertTrue(running["own"])
        with self.assertRaises(HTTPException) as caught:
            claude.send_message(claude.Message(prompt="抢占", host="40", session=sid))
        self.assertEqual(caught.exception.status_code, 409)
        self.wait(sid, "done")
        self.assertEqual([e["x"] for e in self.events(sid)["events"]], [tricky, "收到：" + tricky])
        self.assertEqual(list(work.iterdir()), [])
        claude.send_message(claude.Message(prompt="第二轮", host="38", session=sid))
        self.wait(sid, "running")
        claude.stop_session(sid)
        self.assertEqual(self.wait(sid, "stopped")["error"], "")
        child = claude.send_message(claude.Message(prompt="分叉", host="38", session=sid, fork=True))["id"]
        self.assertEqual(self.wait(child, "running")["parent"], sid)
        self.wait(child, "done")
        for item, text in ((claude.Message(prompt="x", host="38", cwd="/不存在"), "目录不存在"),
                           (claude.Message(prompt="启动失败", host="38", cwd=str(work)), "模拟的启动错误"),
                           (claude.Message(prompt="x", host="38", session=ids["live"]), "正在执行")):
            with self.assertRaises(HTTPException) as caught:
                claude.send_message(item)
            self.assertIn(text, caught.exception.detail)


if __name__ == "__main__":
    unittest.main()
