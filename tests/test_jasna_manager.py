"""Jasna CLI 管理器单元测试（使用临时 SQLite 数据库，不读写线上 data/）。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException

from core import database
from server import file_manager, jasna_manager


class JasnaManagerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("HANNISHUB_DB_PATH")
        os.environ["HANNISHUB_DB_PATH"] = str(Path(self._tmpdir.name) / "test.db")
        database._initialized_path = None
        logs = patch.object(jasna_manager, "LOG_DIR", Path(self._tmpdir.name) / "logs")
        logs.start()
        self.addCleanup(logs.stop)

    def test_full_log_survives_failure_and_write_error(self) -> None:
        work = Path(self._tmpdir.name)
        script = "for i in range(1000): print(i)\nraise SystemExit(1)"
        task = jasna_manager.JasnaTask("failed", "lihan", "", {}, [sys.executable, "-c", script])
        jasna_manager._run_task_thread(task, work)
        self.assertEqual(task.status, "failed")
        self.assertEqual(len(task.logs), 400)
        path = work / "logs/failed.log"
        self.assertEqual(path.read_text().splitlines(), [str(i) for i in range(1000)])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        # 日志目录不可写时任务仍正常结束。
        with (patch.object(jasna_manager.os, "open", side_effect=OSError(28, "No space left on device")),
              self.assertLogs(level="ERROR")):
            task = jasna_manager.JasnaTask("full", "lihan", "", {}, [sys.executable, "-c", "print('ok')"])
            jasna_manager._run_task_thread(task, work)
        self.assertEqual((task.status, list(task.logs)), ("completed", ["ok"]))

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
        root = Path(self._tmpdir.name) / "jasna"
        chunk = b"a" * (1024 * 1024)
        params = {"file_path": "视频.mp4", "size": len(chunk) + 1, "modified": 42, "chunk_size": len(chunk)}

        class Upload:
            def __init__(self, data):
                self.data = data

            async def stream(self):
                yield self.data

        with (patch.object(file_manager, "JASNA_ROOT", root),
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
            self.assertEqual(path, root / "import" / "视频.mp4")
            self.assertEqual(path.read_bytes(), chunk + b"b")
            with database.connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM jasna_uploads").fetchone()[0], 0)

    def test_parallel_chunks_integrity_and_retry(self) -> None:
        size = 1024**2
        root = Path(self._tmpdir.name) / "jasna"
        params = {"file_path": "并发.mp4", "size": 16 * size + 3, "chunk_size": size, "integrity": "crc32"}

        class Chunk:
            def __init__(self, data, gate=None):
                self.headers = {"x-chunk-crc32": f"{zlib.crc32(data):08x}"}
                self.data = data
                self.gate = gate

            async def stream(self):
                if self.gate:
                    await self.gate.wait()
                yield self.data[:100]
                yield self.data[100:]

        async def transfer():
            chunks = [bytes([i]) * size for i in range(16)]
            tail = Chunk(b"end")
            session = file_manager.init_jasna_upload(params, tail)
            uid = session["upload_id"]
            self.assertEqual(session["concurrency"], 16)
            gate = asyncio.Event()
            # 同时保持 16 个请求，倒序写入以验证按偏移拼装。
            writes = [asyncio.create_task(file_manager.upload_chunk(uid, i, Chunk(chunks[i], gate)))
                      for i in reversed(range(16))]
            await asyncio.sleep(0)
            self.assertEqual(len(file_manager._UPLOAD_SESSIONS[uid].writing), 16)
            with self.assertRaises(HTTPException) as busy:
                await file_manager.upload_chunk(uid, 16, tail)
            self.assertEqual(busy.exception.status_code, 429)
            gate.set()
            await asyncio.gather(*writes)
            bad = Chunk(b"end")
            bad.data = b"bad"
            with self.assertRaises(HTTPException) as corrupt:
                await file_manager.upload_chunk(uid, 16, bad)
            self.assertEqual(corrupt.exception.detail, "分片校验失败")
            with self.assertRaises(HTTPException):
                file_manager.complete_chunked_upload(uid, tail)
            await file_manager.upload_chunk(uid, 16, tail)
            result = file_manager.complete_chunked_upload(uid, tail)
            self.assertEqual(Path(result["path"]).read_bytes(), b"".join(chunks) + tail.data)

        with (patch.object(file_manager, "JASNA_ROOT", root),
              patch.object(file_manager, "_request_username", return_value="lihan"),
              patch.dict(file_manager._UPLOAD_SESSIONS, {}, clear=True)):
            asyncio.run(transfer())

    def test_uploaded_names_and_collision(self) -> None:
        root = Path(self._tmpdir.name)
        folder = root / "file" / ("b" * 32)
        folder.mkdir(parents=True)
        source = folder / "-旅行 🎬 [1] 100% #1.MP4"
        source.write_bytes(b"original")
        requested = folder / f"{source.stem}_out.MP4"
        requested.write_bytes(b"previous")
        cli = root / "jasna"
        cli.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "source = pathlib.Path(sys.argv[sys.argv.index('--input') + 1])\n"
            "target = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
            "assert source.name == 'input_abc123.mp4' and target.name == 'output_abc123.mp4'\n"
            "target.write_bytes(source.read_bytes() + b'-processed')\n"
        )
        cli.chmod(0o700)
        config = {"input": str(source), "output": str(requested)}
        with patch.object(file_manager, "JASNA_ROOT", root):
            task = jasna_manager.JasnaTask("abc123", "lihan", "", config, [str(cli)])
            jasna_manager._run_task_thread(task, root)
            self.assertEqual(task.status, "completed", list(task.logs))
            self.assertNotIn(source.stem, task.command)
            self.assertEqual(task.output_path, folder / f"{source.stem}_out_2.MP4")
            self.assertEqual(task.output_path.read_bytes(), b"original-processed")
            self.assertEqual(requested.read_bytes(), b"previous")
            self.assertFalse(task.input_alias.exists())
            self.assertFalse(task.output_alias.exists())
            failed = jasna_manager.JasnaTask("bad", "lihan", "", config, [str(root / "missing")])
            jasna_manager._run_task_thread(failed, root)
            self.assertEqual(failed.status, "failed")
            self.assertFalse(failed.input_alias.exists())
            self.assertEqual(source.read_bytes(), b"original")

    def test_failed_upload_cleans_only_own_intermediates(self) -> None:
        root = Path(self._tmpdir.name)
        folder = root / "file" / ("a" * 32)
        folder.mkdir(parents=True)
        source = folder / "原片.mp4"
        source.write_bytes(b"source")
        other = folder / ".output_other.jasna-resume"
        other.mkdir()
        cli = root / "cli"
        cli.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "out = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
            "out.write_bytes(b'partial')\n"
            "cache = out.with_name('.' + out.stem + '.jasna-resume') / 'render'\n"
            "cache.mkdir(parents=True)\n"
            "(cache / 'chunk').write_bytes(b'data')\n"
            "sys.exit(1)\n"
        )
        cli.chmod(0o700)
        config = {"input": str(source), "output": str(folder / "结果.mp4")}
        with patch.object(file_manager, "JASNA_ROOT", root):
            task = jasna_manager.JasnaTask("abc", "lihan", "", config, [str(cli)])
            jasna_manager._run_task_thread(task, root)
        self.assertEqual(task.status, "failed")
        self.assertEqual(set(folder.iterdir()), {source, other})
        self.assertEqual(source.read_bytes(), b"source")

    def test_import_to_output(self) -> None:
        """原片从 import 取，成片以原名放入 output，修复期间 output 不出现半成品。"""
        root = Path(self._tmpdir.name)
        source = root / "import" / "样例.94.MP4"
        source.parent.mkdir()
        source.write_bytes(b"source")
        cli = root / "cli"
        cli.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "out = pathlib.Path(sys.argv[sys.argv.index('--output') + 1])\n"
            "root = out.parent.parent\n"
            "assert out.parent.name == 'work' and not list((root / 'output').iterdir())\n"
            "out.write_bytes(b'done')\n"
        )
        cli.chmod(0o700)
        with (patch.object(file_manager, "JASNA_ROOT", root),
              patch.object(jasna_manager, "_check_video", return_value=True)):
            config = jasna_manager.place_output({"input": str(source)})
            self.assertEqual(config["output"], str(root / "output" / source.name))
            for pattern, name in (("{original}_x", "样例.94_x.MP4"), ("{original}.mkv", "样例.94.mkv")):
                placed = jasna_manager.place_output({"input": str(source), "output_pattern": pattern})
                self.assertEqual(Path(placed["output"]).name, name)
            with self.assertRaises(ValueError):
                jasna_manager.place_output({"input": str(source), "output_pattern": "../x"})
            task = jasna_manager.JasnaTask("abc", "lihan", "", config, [str(cli)])
            jasna_manager._tasks[task.id] = task
            self.addCleanup(jasna_manager._tasks.clear)
            # 默认保留原片，开启 delete_source 后才删除。
            jasna_manager._run_task_thread(task, root)
            self.assertEqual(task.status, "completed", list(task.logs))
            self.assertTrue(source.exists())
            (root / "output" / source.name).unlink()
            with patch.object(jasna_manager, "_load_hub_settings", return_value={"jasna": {"delete_source": True}}):
                task = jasna_manager.JasnaTask("abd", "lihan", "", dict(config), [str(cli)])
                jasna_manager._tasks[task.id] = task
                jasna_manager._run_task_thread(task, root)
        self.assertEqual(task.status, "completed", list(task.logs))
        self.assertEqual((root / "output" / source.name).read_bytes(), b"done")
        self.assertFalse(source.exists())
        self.assertFalse(list((root / "work").iterdir()))

    def test_long_result_keeps_suffix(self) -> None:
        root = Path(self._tmpdir.name)
        temporary = root / "output.mp4"
        temporary.write_bytes(b"video")
        target = jasna_manager._publish_upload_result(temporary, root / ("长" * 84 + "_out.mp4"))
        self.assertTrue(target.name.endswith("_out.mp4"))
        self.assertLessEqual(len(target.name.encode()), 255)

    def test_no_download_for_unchanged_or_failed_output(self) -> None:
        work = Path(self._tmpdir.name)
        path = work / "old.mp4"
        path.write_bytes(b"original")
        for command in ("pass", "open('old.mp4', 'wb').write(b'partial'); exit(1)"):
            task = jasna_manager.JasnaTask("old", "lihan", "", {"output": str(path)}, [sys.executable, "-c", command])
            jasna_manager._run_task_thread(task, work)
            self.assertFalse(task.snapshot()["downloadable"])

    def test_only_one_repair_until_process_exits(self) -> None:
        task = jasna_manager.JasnaTask("running", "lihan", "", {}, ["jasna"])
        with (patch.object(jasna_manager, "binary_path", return_value=Path(sys.executable)),
              patch.dict(jasna_manager._tasks, {task.id: task}, clear=True),
              patch.object(jasna_manager.threading, "Thread") as thread):
            with self.assertRaisesRegex(ValueError, "已有 Jasna"):
                jasna_manager.start_task("lihan", {"input": "next.mp4"})
            task.status = "stopped"
            task.proc = Mock()
            task.proc.poll.return_value = None
            with self.assertRaisesRegex(ValueError, "已有 Jasna"):
                jasna_manager.start_task("lihan", {"input": "next.mp4"})
            thread.assert_not_called()

    def test_adaptive_vbr_resolution_and_cq(self) -> None:
        source = Path(self._tmpdir.name) / "视频.MP4"
        source.touch()
        config = {"input": str(source), "cq": "26", "adaptive_vbr": True, "ltx_overlap": 33}
        with patch.object(jasna_manager.subprocess, "run") as probe:
            for w, h, limit in [(1280, 720, 1500000), (1080, 1920, 3500000), (3840, 2160, 8500000)]:
                probe.return_value.stdout = json.dumps({"streams": [{"width": w, "height": h}]})
                args = jasna_manager.preview_command(config)["args"]
                self.assertIn(f"rc=vbr,maxrate={limit},bufsize={2 * limit},qmax=51", args)
                self.assertEqual(args[args.index("--cq") + 1], "26")
                self.assertEqual(args[args.index("--ltx-overlap") + 1], "33")
            probe.return_value.stdout = '{"streams":[]}'
            with self.assertRaisesRegex(ValueError, "分辨率"):
                jasna_manager.adaptive_encoding(config)
            probe.reset_mock()
            for override in ({"adaptive_vbr": False}, {"codec": "av1"}, {"video_encoder": "cpu"},
                             {"input": self._tmpdir.name}):
                cfg = jasna_manager.adaptive_encoding({**config, **override, "encoder_settings": "bf=3"})
                self.assertEqual(cfg["encoder_settings"], "bf=3")
            probe.assert_not_called()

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
