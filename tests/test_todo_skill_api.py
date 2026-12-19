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

    def test_p0_validation_done_status_invariant_and_timestamps(self):
        key = todos.get_or_create_api_token("lihan")
        h = {"Authorization": f"Bearer {key}"}

        # 1. priority 传 0 / 4 / 非整数被拒（400 且指明字段）
        for bad_priority in (0, 4, "2", True):
            r = self.client.post("/api/todos", json={"title": "测试", "priority": bad_priority}, headers=h)
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json().get("field"), "priority")

        # 未知字段被拒（400 且指明字段）
        r_unk = self.client.post("/api/todos", json={"title": "测试", "dueDate": "2026-12-20"}, headers=h)
        self.assertEqual(r_unk.status_code, 400)
        self.assertEqual(r_unk.json().get("field"), "dueDate")

        # 子任务重复 id 被拒
        r_dup = self.client.post(
            "/api/todos",
            json={"title": "测试", "subtasks": [{"id": "s1", "title": "a"}, {"id": "s1", "title": "b"}]},
            headers=h,
        )
        self.assertEqual(r_dup.status_code, 400)
        self.assertIn("subtasks", r_dup.json().get("field", ""))

        # 默认 priority=2，ISO 8601 带 +08:00
        created = self.client.post(
            "/api/todos",
            json={"title": "验收任务", "subtasks": [{"id": "s1", "title": "子项", "done": False}]},
            headers=h,
        ).json()
        self.assertEqual(created["priority"], 2)
        self.assertEqual(created["status"], "not_started")
        self.assertFalse(created["done"])
        self.assertIsNone(created["completed_at"])
        self.assertTrue(created["created_at"].endswith("+08:00"))
        self.assertTrue(created["updated_at"].endswith("+08:00"))

        # done=true -> status="done", completed_at 有值, 子任务保持未勾选
        d1 = self.client.patch(f"/api/todos/{created['id']}", json={"done": True}, headers=h).json()
        self.assertTrue(d1["done"])
        self.assertEqual(d1["status"], "done")
        self.assertIsNotNone(d1["completed_at"])
        self.assertTrue(d1["completed_at"].endswith("+08:00"))
        self.assertFalse(d1["subtasks"][0]["done"])

        # 重复标完成不覆盖已有 completed_at
        d2 = self.client.patch(f"/api/todos/{created['id']}", json={"status": "done"}, headers=h).json()
        self.assertEqual(d2["completed_at"], d1["completed_at"])

        # 按 status=done 筛选可查到
        q_done = self.client.get("/api/todos", params={"status": "done"}, headers=h).json()
        self.assertEqual([t["id"] for t in q_done["todos"]], [created["id"]])

        # done=false 不传 status -> 回到 not_started 且清空 completed_at
        r1 = self.client.patch(f"/api/todos/{created['id']}", json={"done": False}, headers=h).json()
        self.assertFalse(r1["done"])
        self.assertEqual(r1["status"], "not_started")
        self.assertIsNone(r1["completed_at"])

        # status="done" 标完成，然后直接传 status="in_progress" 恢复未完成
        d3 = self.client.patch(f"/api/todos/{created['id']}", json={"status": "done"}, headers=h).json()
        self.assertTrue(d3["done"])
        self.assertIsNotNone(d3["completed_at"])
        r2 = self.client.patch(f"/api/todos/{created['id']}", json={"status": "in_progress"}, headers=h).json()
        self.assertFalse(r2["done"])
        self.assertEqual(r2["status"], "in_progress")
        self.assertIsNone(r2["completed_at"])

        # 冲突的 done + status 返回 400
        bad_combo = self.client.patch(
            f"/api/todos/{created['id']}", json={"done": True, "status": "in_progress"}, headers=h,
        )
        self.assertEqual(bad_combo.status_code, 400)

    def test_p1_progress_edit_delete_and_batch_update(self):
        key = todos.get_or_create_api_token("lihan")
        h = {"Authorization": f"Bearer {key}"}

        t1 = self.client.post("/api/todos", json={"title": "任务一"}, headers=h).json()
        t2 = self.client.post("/api/todos", json={"title": "任务二"}, headers=h).json()

        # 追加、编辑、删除进度
        p = self.client.post(f"/api/todos/{t1['id']}/progress", json={"text": "初稿"}, headers=h).json()
        self.assertTrue(p["created_at"].endswith("+08:00"))
        self.assertTrue(p["updated_at"].endswith("+08:00"))

        edited = self.client.patch(
            f"/api/todos/{t1['id']}/progress/{p['id']}", json={"text": "初稿已修订"}, headers=h,
        )
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()["progress"][0]["text"], "初稿已修订")

        # 空 text -> 400；不存在的 progress_id -> 404
        self.assertEqual(
            self.client.patch(f"/api/todos/{t1['id']}/progress/{p['id']}", json={"text": "  "}, headers=h).status_code,
            400,
        )
        self.assertEqual(
            self.client.patch(f"/api/todos/{t1['id']}/progress/nonexistent123", json={"text": "x"}, headers=h).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/api/todos/{t1['id']}/progress/nonexistent123", headers=h).status_code,
            404,
        )

        deleted_prog = self.client.delete(f"/api/todos/{t1['id']}/progress/{p['id']}", headers=h)
        self.assertEqual(deleted_prog.status_code, 200)
        self.assertEqual(deleted_prog.json()["progress"], [])

        # batch-update 原子性：第二条 id 写错，整批不生效（t1 保持未完成、无进度）
        bad_batch = self.client.post(
            "/api/todos/batch-update",
            json={
                "items": [
                    {"id": t1["id"], "patch": {"done": True}, "progress_text": "应回滚"},
                    {"id": "0000000000000000", "patch": {"done": True}},
                ]
            },
            headers=h,
        )
        self.assertEqual(bad_batch.status_code, 400)
        self.assertIn("items[1]", bad_batch.json().get("field", ""))
        check_t1 = self.client.get(f"/api/todos/{t1['id']}", headers=h).json()
        self.assertFalse(check_t1["done"])
        self.assertEqual(check_t1["progress"], [])

        # batch-update 重复 id 返回 400
        dup_batch = self.client.post(
            "/api/todos/batch-update",
            json={"items": [{"id": t1["id"], "patch": {"done": True}}, {"id": t1["id"], "patch": {"done": True}}]},
            headers=h,
        )
        self.assertEqual(dup_batch.status_code, 400)

        # batch-update 正常一次标完成多条并追加进度，返回顺序与传入一致
        ok_batch = self.client.post(
            "/api/todos/batch-update",
            json={
                "items": [
                    {"id": t2["id"], "patch": {"done": True}, "progress_text": "任务二完成"},
                    {"id": t1["id"], "patch": {"status": "done"}, "progress_text": "任务一完成"},
                ]
            },
            headers=h,
        )
        self.assertEqual(ok_batch.status_code, 200, ok_batch.text)
        updated = ok_batch.json()["updated"]
        self.assertEqual([u["id"] for u in updated], [t2["id"], t1["id"]])
        self.assertTrue(all(u["done"] and u["status"] == "done" and len(u["progress"]) == 1 for u in updated))

    def test_p2_computed_fields_and_my_day_set_at(self):
        key = todos.get_or_create_api_token("lihan")
        h = {"Authorization": f"Bearer {key}"}

        # 构造逾期 3 天 + 顺延 2 天的未完成任务
        t = self.client.post(
            "/api/todos",
            json={"title": "逾期且顺延", "due_date": "2026-12-17", "my_day": "2026-12-18"},
            headers=h,
            params={"today": "2026-12-20"},
        ).json()
        self.assertEqual(t["computed_as_of"], "2026-12-20")
        self.assertTrue(t["is_overdue"])
        self.assertEqual(t["overdue_days"], 3)
        self.assertEqual(t["days_until_due"], -3)
        self.assertEqual(t["carried_days"], 2)
        self.assertIsNotNone(t["my_day_set_at"])
        self.assertTrue(t["my_day_set_at"].endswith("+08:00"))

        # 带 today 查询列表也返回正确计算字段和顶层 computed_as_of
        q = self.client.get("/api/todos", params={"today": "2026-12-20"}, headers=h).json()
        self.assertEqual(q["computed_as_of"], "2026-12-20")
        self.assertEqual(q["todos"][0]["overdue_days"], 3)
        self.assertEqual(q["todos"][0]["carried_days"], 2)

        # 清空 my_day 时 my_day_set_at 同步清空；标完成后 is_overdue=False, overdue_days=0, carried_days=0
        cleared = self.client.patch(
            f"/api/todos/{t['id']}", json={"my_day": "", "done": True}, headers=h, params={"today": "2026-12-20"},
        ).json()
        self.assertIsNone(cleared["my_day_set_at"])
        self.assertFalse(cleared["is_overdue"])
        self.assertEqual(cleared["overdue_days"], 0)
        self.assertEqual(cleared["carried_days"], 0)
        self.assertEqual(cleared["days_until_due"], -3)


if __name__ == "__main__":
    unittest.main()
