"""Jasna CLI 管理器单元测试（使用临时 SQLite 数据库，不读写线上 data/）。"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from core import database
from server import file_manager, jasna_manager


class JasnaManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("HANNISHUB_DB_PATH")
        os.environ["HANNISHUB_DB_PATH"] = str(Path(self._tmpdir.name) / "test.db")
        database._initialized_path = None

    def tearDown(self) -> None:
        if self._old_db is None:
            os.environ.pop("HANNISHUB_DB_PATH", None)
        else:
            os.environ["HANNISHUB_DB_PATH"] = self._old_db
        database._initialized_path = None
        self._tmpdir.cleanup()

    def test_download_only_current_result_for_owner(self) -> None:
        work = Path(self._tmpdir.name)
        path = work / "结果.mp4"
        task = jasna_manager.JasnaTask(
            "result", "lihan", "", {"output": path.name},
            [sys.executable, "-c", "from pathlib import Path; Path('结果.mp4').write_bytes(b'video')"],
        )
        with patch.dict(jasna_manager._tasks, {task.id: task}):
            self.assertIsNone(jasna_manager.download_path(task.id, "lihan"))
            jasna_manager._run_task_thread(task, work)
            self.assertTrue(task.snapshot()["downloadable"])
            self.assertEqual(jasna_manager.download_path(task.id, "lihan"), path)
            self.assertIsNone(jasna_manager.download_path(task.id, "guest"))
            # 清空内存任务，验证重启后仍可从同一链接下载。
            with patch.dict(jasna_manager._tasks, {}, clear=True):
                self.assertEqual(jasna_manager.download_path(task.id, "lihan"), path)
                self.assertIsNone(jasna_manager.download_path(task.id, "guest"))
                self.assertTrue(jasna_manager.get_task(task.id, "lihan")["downloadable"])
                self.assertEqual(jasna_manager.list_tasks("guest"), [])
                self.assertEqual(jasna_manager.list_tasks("lihan")[0]["id"], task.id)
                jasna_manager.delete_task(task.id, "lihan")
                self.assertIsNone(jasna_manager.download_path(task.id, "lihan"))
            path.write_bytes(b"changed")
            self.assertIsNone(jasna_manager.download_path(task.id, "lihan"))

    def test_resume_upload_after_restart(self) -> None:
        root = Path(self._tmpdir.name) / "jasna/file"
        chunk = b"a" * (1024 * 1024)
        params = {"file_path": "视频.mp4", "size": len(chunk) + 1, "modified": 42, "chunk_size": len(chunk)}

        class Upload:
            def __init__(self, data):
                self.data = data

            async def stream(self):
                yield self.data

        with (patch.object(file_manager, "JASNA_UPLOAD_ROOT", root),
              patch.object(file_manager, "_request_username", return_value="lihan"),
              patch.dict(file_manager._UPLOAD_SESSIONS, {}, clear=True)):
            request = Upload(chunk)
            first = file_manager.init_jasna_upload(params, request)
            asyncio.run(file_manager.upload_chunk(first["upload_id"], 0, request))
            file_manager._UPLOAD_SESSIONS.clear()
            second = file_manager.init_jasna_upload(params, request)
            self.assertEqual(second["checksums"], {"0": zlib.crc32(chunk)})
            self.assertNotEqual(first["upload_id"], second["upload_id"])
            asyncio.run(file_manager.upload_chunk(second["upload_id"], 1, Upload(b"b")))
            result = file_manager.complete_chunked_upload(second["upload_id"], request)
            path = Path(result["path"])
            self.assertEqual(path.parent.parent, root)
            self.assertEqual(path.read_bytes(), chunk + b"b")
            with database.connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jasna_uploads").fetchone()[0], 0)

    def test_no_download_for_unchanged_or_failed_output(self) -> None:
        work = Path(self._tmpdir.name)
        path = work / "old.mp4"
        path.write_bytes(b"original")
        for command in ("pass", "open('old.mp4', 'wb').write(b'partial'); exit(1)"):
            task = jasna_manager.JasnaTask("old", "lihan", "", {"output": str(path)}, [sys.executable, "-c", command])
            jasna_manager._run_task_thread(task, work)
            self.assertFalse(task.snapshot()["downloadable"])

    def test_build_cli_args_ltx_default(self) -> None:
        args = jasna_manager.build_cli_args(
            {
                "input": "~/Videos/sample.mp4",
                "output": "~/Videos/sample_out.mp4",
                "restoration_model_name": "ltx",
                "ltx_large_canvas": True,
                "ltx_overlap": 33,
                "ltx_vae_encoder": "half",
                "ltx_auto_split": 0,
                "secondary_restoration": "rtx-super-res",
                "rtx_quality": "ultra",
                "upscale": "span",
                "upscale_height": 2160,
                "codec": "av1",
                "cq": "30",
            },
            require_input=True,
        )
        self.assertIn("--input", args)
        self.assertNotIn("~/Videos/sample.mp4", args)  # ~ 已展开
        self.assertIn("--restoration-model-name", args)
        self.assertIn("ltx", args)
        self.assertIn("--ltx-large-canvas", args)
        self.assertIn("--ltx-overlap", args)
        self.assertIn("33", args)
        self.assertIn("--ltx-vae-encoder", args)
        self.assertIn("half", args)
        self.assertIn("--ltx-auto-split", args)
        self.assertIn("0", args)
        self.assertIn("--secondary-restoration", args)
        self.assertIn("rtx-super-res", args)
        self.assertIn("--rtx-quality", args)
        self.assertIn("ultra", args)
        self.assertIn("--upscale", args)
        self.assertIn("span", args)
        self.assertIn("--codec", args)
        self.assertIn("av1", args)
        self.assertIn("--cq", args)
        self.assertIn("30", args)

    def test_build_cli_args_validation(self) -> None:
        with self.assertRaises(ValueError):
            jasna_manager.build_cli_args({"input": ""}, require_input=True)
        with self.assertRaises(ValueError):
            jasna_manager.build_cli_args({"restoration_model_name": "invalid-model"})
        with self.assertRaises(ValueError):
            jasna_manager.build_cli_args({"upscale": "span", "upscale_height": 1081})

    def test_profiles_crud(self) -> None:
        initial = jasna_manager.list_profiles("lihan")
        self.assertEqual(initial["active"], "LTX 默认")
        self.assertGreaterEqual(len(initial["profiles"]), 3)

        saved = jasna_manager.save_profile(
            "lihan",
            "我的 LTX 4K",
            {"restoration_model_name": "ltx-4step", "ltx_large_canvas": True, "codec": "hevc"},
        )
        self.assertEqual(saved["active"], "我的 LTX 4K")
        custom = next(p for p in saved["profiles"] if p["name"] == "我的 LTX 4K")
        self.assertFalse(custom["builtin"])
        self.assertEqual(custom["config"]["restoration_model_name"], "ltx-4step")
        self.assertTrue(custom["config"]["ltx_large_canvas"])

        # 账号隔离：其他账号看不到 lihan 的自定义配置
        other = jasna_manager.list_profiles("other_user")
        self.assertFalse(any(p["name"] == "我的 LTX 4K" for p in other["profiles"]))

        after_del = jasna_manager.delete_profile("lihan", "我的 LTX 4K")
        self.assertFalse(any(p["name"] == "我的 LTX 4K" for p in after_del["profiles"]))


if __name__ == "__main__":
    unittest.main()
