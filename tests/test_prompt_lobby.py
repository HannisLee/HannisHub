"""提示词大厅（prompt_service/lobby.py）单元测试，使用临时 SQLite 数据库。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

from prompt_service import lobby


class PromptLobbyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._old_db = os.environ.get("HANNISHUB_DB_PATH")
        os.environ["HANNISHUB_DB_PATH"] = str(Path(self._tmpdir.name) / "test.db")

    def tearDown(self) -> None:
        if self._old_db is None:
            os.environ.pop("HANNISHUB_DB_PATH", None)
        else:
            os.environ["HANNISHUB_DB_PATH"] = self._old_db
        self._tmpdir.cleanup()

    def test_label_and_item_crud_and_owner_isolation(self) -> None:
        label_code = lobby.create_label("lihan", {"name": "编程", "color": "sky"})
        label_write = lobby.create_label("lihan", {"name": "写作"})
        self.assertEqual(label_code["color"], "sky")
        self.assertEqual(label_write["name"], "写作")

        # 重名 Label 拒绝
        with self.assertRaises(HTTPException) as ctx:
            lobby.create_label("lihan", {"name": "编程"})
        self.assertEqual(ctx.exception.status_code, 409)

        # 不同账号允许同名且数据完全隔离
        other_label = lobby.create_label("alice", {"name": "编程"})
        self.assertNotEqual(other_label["id"], label_code["id"])

        item1 = lobby.create_item(
            "lihan",
            {
                "title": "代码审查",
                "content": "请审查以下代码并指出潜在问题。\n保留清晰结论。",
                "note": "日常 PR 使用",
                "labels": [label_code["id"]],
                "pinned": False,
            },
        )
        item2 = lobby.create_item(
            "lihan",
            {
                "title": "置顶模板",
                "content": "你是资深架构师。",
                "labels": [label_code["id"], label_write["id"]],
                "pinned": True,
            },
        )

        # 跨账号引用他人的 Label 应报错
        with self.assertRaises(HTTPException) as ctx:
            lobby.create_item("lihan", {"content": "test", "labels": [other_label["id"]]})
        self.assertEqual(ctx.exception.status_code, 400)

        data = lobby.list_lobby("lihan")
        self.assertEqual(len(data["labels"]), 2)
        self.assertEqual([item["id"] for item in data["items"]], [item2["id"], item1["id"]])

        # 修改 Label 名称与颜色
        renamed = lobby.update_label("lihan", label_code["id"], {"name": "工程代码", "color": "sage"})
        self.assertEqual(renamed["name"], "工程代码")
        self.assertEqual(renamed["color"], "sage")

        # 修改提示词内容与置顶状态
        updated = lobby.update_item("lihan", item1["id"], {"pinned": True, "title": "深度代码审查"})
        self.assertTrue(updated["pinned"])
        self.assertEqual(updated["title"], "深度代码审查")

        # 删除 Label 时应同步清理提示词中的关联 ID
        lobby.delete_label("lihan", label_code["id"])
        after_delete = lobby.list_lobby("lihan")
        by_id = {item["id"]: item for item in after_delete["items"]}
        self.assertEqual(by_id[item1["id"]]["labels"], [])
        self.assertEqual(by_id[item2["id"]]["labels"], [label_write["id"]])

        # 删除提示词与账号清理
        lobby.delete_item("lihan", item1["id"])
        self.assertEqual(len(lobby.list_lobby("lihan")["items"]), 1)
        lobby.purge_user("lihan")
        empty = lobby.list_lobby("lihan")
        self.assertEqual(empty["labels"], [])
        self.assertEqual(empty["items"], [])
        # alice 的数据不受影响
        self.assertEqual(len(lobby.list_lobby("alice")["labels"]), 1)


if __name__ == "__main__":
    unittest.main()
