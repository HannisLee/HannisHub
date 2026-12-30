"""使用临时库和模拟任务验证 Jasna 队列的顺序与恢复。"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from core import database
from server import jasna_queue as queue


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.inputs = [str(root / f"样例 {i}.mp4") for i in range(3)]
        for name in self.inputs:
            Path(name).write_bytes(b"source")
        self.tasks = []
        self.started = []
        for mock in (patch.dict(os.environ, {"HANNISHUB_DB_PATH": str(root / "test.db")}),
                     patch.object(queue.jasna_client, "task_request", self.rpc),
                     patch.object(queue.file_manager, "JASNA_ROOT", root / "jasna"),
                     patch.dict(queue._watched, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)
        self.addCleanup(setattr, database, "_initialized_path", None)

    def rpc(self, action, owner, **kwargs):
        if action == "list":
            return {"tasks": [t for t in self.tasks if t["owner"] == owner]}
        self.assertEqual(action, "start")
        self.assertFalse(any(t["status"] == "running" for t in self.tasks))
        self.started.append(kwargs["config"])
        task = {"input": kwargs["config"]["input"], "status": "running", "owner": owner,
                "created_at": time.time()}
        self.tasks.append(task)
        return task

    def add(self, *indices):
        return queue.enqueue("lihan", queue.Batch(profile_name="测试", configs=[
            {"input": self.inputs[i], "cq": 24+i} for i in indices]))

    def test_fifo_and_existing_job(self):
        self.tasks.append({"input": self.inputs[0], "owner": "lihan", "status": "running"})
        self.add(1, 2)
        queue.dispatch_one("lihan")
        self.assertFalse(self.started)
        for index in (0, 1):
            with self.assertRaises(HTTPException) as err:
                self.add(index)
            self.assertEqual(err.exception.status_code, 409)
        self.tasks[0]["status"] = "completed"
        queue.dispatch_one("lihan")
        queue.dispatch_one("lihan")
        self.assertEqual(len(self.started), 1)
        self.tasks[-1]["status"] = "failed"
        queue.dispatch_one("lihan")
        self.assertEqual([c["input"] for c in self.started], self.inputs[1:])
        self.assertEqual([c["cq"] for c in self.started], [25, 26])
        self.assertFalse(queue.has_pending("lihan"))

    def test_cancel_missing_and_isolation(self):
        self.add(0, 1, 2)
        first = queue.snapshot("lihan")["queue"][0]
        self.assertFalse(queue.snapshot("guest")["queue"])
        with self.assertRaises(HTTPException):
            queue.remove("guest", first["id"])
        queue.remove("lihan", first["id"])
        self.assertTrue(Path(first["input"]).exists())
        Path(self.inputs[1]).unlink()
        queue.dispatch_one("lihan")
        self.assertTrue(queue.snapshot("lihan")["queue"][0]["error"])
        queue.dispatch_one("lihan")
        self.assertEqual(self.started[0]["input"], self.inputs[2])

    def names(self, owner="lihan"):
        return [Path(q["input"]).name for q in queue.snapshot(owner)["queue"]]

    def test_move_controls_dispatch_order(self):
        self.add(0, 1, 2)
        first, second, third = [q["id"] for q in queue.snapshot("lihan")["queue"]]
        for owner, item, before in (("guest", first, None), ("lihan", 999, None), ("lihan", first, 999)):
            with self.assertRaises(HTTPException) as err:
                queue.move(owner, item, queue.Move(before=before))
            self.assertEqual(err.exception.status_code, 409)
        queue.move("lihan", third, queue.Move(before=first))
        self.assertEqual(self.names(), ["样例 2.mp4", "样例 0.mp4", "样例 1.mp4"])
        queue.move("lihan", first, queue.Move())
        self.assertEqual(self.names(), ["样例 2.mp4", "样例 1.mp4", "样例 0.mp4"])
        # 新入队项仍排在末尾。
        queue.remove("lihan", second)
        self.add(1)
        self.assertEqual(self.names(), ["样例 2.mp4", "样例 0.mp4", "样例 1.mp4"])
        for _ in range(3):
            queue.dispatch_one("lihan")
            self.tasks[-1]["status"] = "completed"
        self.assertEqual([c["input"] for c in self.started], [self.inputs[i] for i in (2, 0, 1)])

    def test_submitted_item_stays_first(self):
        self.add(0, 1, 2)
        first, second, third = [q["id"] for q in queue.snapshot("lihan")["queue"]]
        with database.transaction() as conn:
            conn.execute("UPDATE jasna_queue SET submitted=? WHERE id=?", (time.time(), second))
        self.assertEqual(self.names()[0], "样例 1.mp4")
        with self.assertRaises(HTTPException):
            queue.move("lihan", second, queue.Move())
        queue.move("lihan", third, queue.Move(before=first))
        self.assertEqual(self.names(), ["样例 1.mp4", "样例 2.mp4", "样例 0.mp4"])
        queue.dispatch_one("lihan")
        self.assertFalse(self.started)

    def test_end_action_follows_tail(self):
        queue.enqueue("lihan", queue.Batch(configs=[
            {"input": name, "post_export_action": "shutdown"} for name in self.inputs]))
        ids = [q["id"] for q in queue.snapshot("lihan")["queue"]]
        queue.move("lihan", ids[2], queue.Move(before=ids[0]))
        for _ in range(3):
            queue.dispatch_one("lihan")
            self.tasks[-1]["status"] = "completed"
        self.assertEqual([Path(c["input"]).name for c in self.started],
                         ["样例 2.mp4", "样例 0.mp4", "样例 1.mp4"])
        self.assertEqual([c["post_export_action"] for c in self.started], ["none", "none", "shutdown"])

    def test_reconcile_lost_reply(self):
        self.add(0)
        def lost(action, owner, **kwargs):
            result = self.rpc(action, owner, **kwargs)
            if action == "start":
                raise HTTPException(503, "响应丢失")
            return result
        with patch.object(queue.jasna_client, "task_request", lost), self.assertRaises(HTTPException):
            queue.dispatch_one("lihan")
        self.tasks[-1]["status"] = "completed"
        queue.dispatch_one("lihan")
        self.assertFalse(queue.has_pending("lihan"))
        self.assertEqual(len(self.started), 1)

    def scan(self, valid=True, settle=0):
        with (patch.object(queue, "_SETTLE_SECONDS", settle),
              patch.object(queue.jasna_manager, "_check_video", return_value=valid)):
            return queue.scan_imports("lihan")

    def test_import_scan(self):
        self.scan()
        folder = queue.file_manager.jasna_dir("import")
        first = folder / "B 原名.MP4"
        with first.open("wb") as writer:
            writer.write(b"part")
            writer.flush()
            self.assertEqual(self.scan(), 0)  # 仍在写入
        for name in ("C.mp4.part", ".A.mp4.x1", "说明.txt"):
            (folder / name).write_bytes(b"x")
        (folder / "空.mp4").touch()
        self.assertEqual(self.scan(settle=60), 0)  # 大小尚未稳定足够久
        self.assertEqual(self.scan(), 1)
        self.assertEqual(self.scan(), 0)
        self.assertEqual(self.names(), [first.name])
        # 移出队列后不会反复入队，内容更换后重新入队。
        queue.remove("lihan", queue.snapshot("lihan")["queue"][0]["id"])
        self.assertEqual(self.scan(), 0)
        first.write_bytes(b"new content")
        self.assertEqual(self.scan(valid=False), 1)
        self.assertIn("没有传完", queue.snapshot("lihan")["queue"][0]["error"])
        first.write_bytes(b"complete content")
        self.assertEqual(self.scan(), 1)
        self.assertIsNone(queue.snapshot("lihan")["queue"][0]["error"])
        queue.dispatch_one("lihan")
        self.assertEqual(self.started[0]["output"], str(queue.file_manager.jasna_dir("output") / first.name))
        # 原片删除后清理登记，同名文件可以再次传入。
        first.unlink()
        self.scan()
        with database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jasna_imports").fetchone()[0], 0)

    def test_web_upload_is_not_scanned_again(self):
        self.scan()
        path = queue.file_manager.jasna_dir("import") / "网页.mp4"
        path.write_bytes(b"x")
        queue.file_manager.mark_jasna_import("lihan", path)
        self.assertEqual(self.scan(), 0)

    def test_legacy_item_goes_to_output(self):
        source = queue.file_manager.jasna_dir("file") / ("a" * 32) / "旧.mp4"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"x")
        with database.transaction() as conn:
            conn.execute("INSERT INTO jasna_queue(owner,input,profile,config) VALUES(?,?,?,?)",
                         ("lihan", str(source), "", queue.json.dumps(
                             {"input": str(source), "output": str(source.with_name("旧_out.mp4"))})))
        # 旧版修复后台先在空闲时重启，下一轮才派发。
        with patch.object(queue.jasna_client, "restart_service", return_value=True) as restart:
            queue.dispatch_one("lihan")
        restart.assert_called_once()
        self.assertFalse(self.started)
        queue.dispatch_one("lihan")
        self.assertEqual(self.started[0]["output"], str(queue.file_manager.jasna_dir("output") / "旧.mp4"))
