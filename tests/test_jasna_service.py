"""临时套接字、假 CLI 及临时库覆盖独立修复后台。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from core import database
from server import jasna_client, jasna_manager


class JasnaServiceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sock = self.root / "private" / "tasks.sock"
        self.settings = self.root / "settings.json"
        env = patch.dict(os.environ, {
            "HOME": str(self.root),
            "HANNISHUB_DB_PATH": str(self.root / "test.db"),
            "HANNISHUB_JASNA_SOCKET": str(self.sock),
            "HANNISHUB_JASNA_SETTINGS_PATH": str(self.settings),
        })
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(setattr, database, "_initialized_path", None)
        cli = self.root / "cli"
        cli.write_text(f"""#!{sys.executable}
import sys, time
from pathlib import Path
print("修复中 42%", flush=True)
for _ in range(150):
    if Path("continue").exists():
        Path(sys.argv[sys.argv.index("--output")+1]).write_bytes(b"result")
        break
    time.sleep(0.1)
""")
        cli.chmod(0o700)
        self.settings.write_text(json.dumps({"jasna": {"binary_path": str(cli)}}))
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"original")
        self.config = {"input": str(self.source), "output": str(self.root / "out.mp4")}

    def launch(self):
        proc = subprocess.Popen([sys.executable, "-m", "server.jasna_service"])
        self.addCleanup(proc.wait, timeout=5)
        self.addCleanup(proc.terminate)
        self.wait_for(lambda: self.sock.is_socket())

    def wait_for(self, condition):
        for _ in range(100):
            if condition():
                return
            time.sleep(0.05)
        self.fail("等待独立修复服务超时")

    def test_independent_worker(self):
        call = jasna_client.task_request
        self.assertEqual(call("list", "lihan"), {"tasks": [], "version": jasna_client.SERVICE_VERSION})
        self.launch()
        self.assertEqual(self.sock.parent.stat().st_mode & 0o777, 0o700)
        # 启动请求由短命客户端发出，客户端退出后再从另一进程接管。
        script = ('from server.jasna_client import task_request; '
                  f'print(task_request("start", "lihan", config={self.config!r})["id"])')
        tid = subprocess.check_output([sys.executable, "-c", script], text=True).strip()
        self.wait_for(lambda: "修复中 42%" in call("get", "lihan", tid)["logs"])
        self.assertEqual(call("list", "lihan")["tasks"][0]["id"], tid)
        self.assertEqual(call("list", "guest")["tasks"], [])
        with self.assertRaises(HTTPException) as missing:
            call("stop", "guest", tid)
        self.assertEqual(missing.exception.status_code, 404)
        with self.assertRaises(HTTPException) as busy:
            call("start", "lihan", config=self.config)
        self.assertEqual(busy.exception.status_code, 400)
        (self.root / "continue").touch()
        self.wait_for(lambda: call("get", "lihan", tid)["status"] == "completed")
        self.assertEqual(jasna_manager.download_path(tid, "lihan").read_bytes(), b"result")
        call("delete", "lihan", tid)
        self.assertIsNone(jasna_manager.download_path(tid, "lihan"))
        (self.root / "continue").unlink()
        tid = call("start", "lihan", config=self.config)["id"]
        self.wait_for(lambda: bool(call("get", "lihan", tid)["logs"]))
        self.assertEqual(call("stop", "lihan", tid)["status"], "stopped")

    def test_missing_service_does_not_start_local_cli(self):
        with patch("server.jasna_client._start_service", side_effect=TimeoutError), \
                patch.object(jasna_manager, "start_task") as start, \
                self.assertLogs(level="ERROR"), self.assertRaises(HTTPException) as exc:
            jasna_client.task_request("start", "lihan", config=self.config)
        self.assertEqual(exc.exception.status_code, 503)
        start.assert_not_called()

    def test_activation_only_on_start(self):
        with patch.dict(os.environ, {"HANNISHUB_JASNA_SOCKET": "", "HANNISHUB_DB_PATH": "",
                                     "XDG_RUNTIME_DIR": str(self.root)}), \
                patch("server.jasna_client.subprocess.run", side_effect=OSError) as run, \
                patch.object(jasna_manager, "list_tasks", return_value=[]):
            jasna_client.task_request("list", "lihan")
            run.assert_not_called()
            with self.assertLogs(level="ERROR"), self.assertRaises(HTTPException):
                jasna_client.task_request("start", "lihan", config=self.config)
            run.assert_called_once_with(["systemctl", "--user", "start", "hannishub-jasna.service"],
                                        check=True, timeout=10)
