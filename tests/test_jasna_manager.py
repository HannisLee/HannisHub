"""Jasna CLI 管理器单元测试（使用临时 SQLite 数据库，不读写线上 data/）。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from core import database
from server import jasna_manager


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
