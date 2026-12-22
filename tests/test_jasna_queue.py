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
                     patch.object(queue.jasna_client, "task_request", self.rpc)):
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
