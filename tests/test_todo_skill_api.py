"""工位待办 PA Skill 外部 API 与 Bearer 密钥鉴权测试（使用临时库与临时用户表，不读写线上 data/）。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as hub_app
from chatworld import todos
from core import auth


class TodoSkillApiTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        root = Path(self._dir.name)
        users = {
            "lihan": {"username": "lihan", "password_hash": "x", "session_version": 1},
            "alice": {"username": "alice", "password_hash": "x", "session_version": 1},
        }
        for patcher in (
            patch.dict("os.environ", {"HANNISHUB_DB_PATH": str(root / "test.db")}),
            patch.object(auth, "_user_map", return_value=users),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(hub_app.app, base_url="http://testserver")

    def test_token_lifecycle_and_isolation(self):
        t1 = todos.get_or_create_api_token("lihan")
        self.assertTrue(t1.startswith(todos.API_TOKEN_PREFIX))
        self.assertEqual(todos.get_or_create_api_token("lihan"), t1)
        self.assertEqual(todos.resolve_api_token(t1), "lihan")

        t_alice = todos.get_or_create_api_token("alice")
        self.assertNotEqual(t1, t_alice)
        self.assertEqual(todos.resolve_api_token(t_alice), "alice")

        t2 = todos.rotate_api_token("lihan")
        self.assertNotEqual(t1, t2)
        self.assertIsNone(todos.resolve_api_token(t1))
        self.assertEqual(todos.resolve_api_token(t2), "lihan")
        self.assertIsNone(todos.resolve_api_token("invalid_token"))

    def test_bearer_crud_query_and_scope_boundary(self):
        key_lihan = todos.get_or_create_api_token("lihan")
        key_alice = todos.get_or_create_api_token("alice")
        h_lihan = {"Authorization": f"Bearer {key_lihan}"}
        h_alice = {"X-Todo-Api-Key": key_alice}

        # 无 Origin、无 Cookie，直接用 Bearer Token 创建分区与待办
        space_resp = self.client.post("/api/todos/spaces", json={"name": "学习"}, headers=h_lihan)
        self.assertEqual(space_resp.status_code, 200, space_resp.text)
        study_space = space_resp.json()

        create_resp = self.client.post(
            "/api/todos",
            json={
                "title": "阅读论文",
                "space": study_space["id"],
                "list": "科研",
                "priority": 3,
                "my_day": "2026-12-20",
                "status": "in_progress",
                "note": "重点看实验章节",
            },
            headers=h_lihan,
        )
        self.assertEqual(create_resp.status_code, 200, create_resp.text)
        item = create_resp.json()

        # 单条详情
        detail = self.client.get(f"/api/todos/{item['id']}", headers=h_lihan)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["title"], "阅读论文")

        # 账号隔离：alice 看不到 lihan 的待办
        self.assertEqual(self.client.get(f"/api/todos/{item['id']}", headers=h_alice).status_code, 404)
        self.assertEqual(self.client.get("/api/todos", headers=h_alice).json()["todos"], [])

        # 追加进度并标记完成
        prog = self.client.post(
            f"/api/todos/{item['id']}/progress",
            json={"text": "已读完方法部分", "status": "blocked"},
            headers=h_lihan,
        )
        self.assertEqual(prog.status_code, 200)
        self.assertEqual(prog.json()["status"], "blocked")

        # 条件筛选（按分区名、状态、关键词、今天）
        q_space = self.client.get("/api/todos", params={"space": "学习", "status": "blocked"}, headers=h_lihan)
        self.assertEqual(len(q_space.json()["todos"]), 1)
        q_text = self.client.get("/api/todos", params={"q": "方法部分"}, headers=h_lihan)
        self.assertEqual(len(q_text.json()["todos"]), 1)
        q_today = self.client.get("/api/todos", params={"today": "2026-12-20"}, headers=h_lihan)
        self.assertEqual(len(q_today.json()["todos"]), 1)

        # 修改与删除
        patch_resp = self.client.patch(f"/api/todos/{item['id']}", json={"done": True}, headers=h_lihan)
        self.assertEqual(patch_resp.status_code, 200)
        self.assertTrue(patch_resp.json()["done"])
        self.assertEqual(len(self.client.get("/api/todos", params={"done": "false"}, headers=h_lihan).json()["todos"]), 0)

        del_resp = self.client.delete(f"/api/todos/{item['id']}", headers=h_lihan)
        self.assertEqual(del_resp.status_code, 200)
        self.assertEqual(self.client.get(f"/api/todos/{item['id']}", headers=h_lihan).status_code, 404)

        # 权限边界：待办密钥不能访问密钥管理接口或其他 Hub 接口
        self.assertEqual(self.client.get("/api/todos/api-key", headers=h_lihan).status_code, 401)
        self.assertEqual(self.client.post("/api/todos/api-key/rotate", headers=h_lihan).status_code, 403)
        self.assertEqual(self.client.get("/api/users", headers=h_lihan).status_code, 401)
        self.assertEqual(
            self.client.get("/api/todos", headers={"Authorization": "Bearer htodo_invalid"}).status_code,
            401,
        )

    def test_settings_page_and_key_api_for_session_user(self):
        with patch.object(auth, "current_username", return_value="alice"), patch.object(hub_app, "current_username", return_value="alice"):
            res = self.client.get("/api/todos/api-key")
            self.assertEqual(res.status_code, 200)
            first_key = res.json()["api_key"]
            self.assertTrue(first_key.startswith(todos.API_TOKEN_PREFIX))

            rot = self.client.post("/api/todos/api-key/rotate", headers={"Origin": "http://testserver"})
            self.assertEqual(rot.status_code, 200)
            self.assertNotEqual(rot.json()["api_key"], first_key)

            # 普通账号放行 /todo/settings 导航数据
            self.assertTrue(auth._regular_user_allowed("/todo/settings", "GET"))
            self.assertTrue(auth._regular_user_allowed("/todo/settings/index.txt", "GET"))


if __name__ == "__main__":
    unittest.main()
