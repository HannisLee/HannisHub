"""工位待办、聊天大厅工位认领与留言板：按账号隔离、字段校验、排序与清理、认领冲突，以及多人同步的坐姿、表情与说话。
全部使用临时库与临时资料文件，不读写线上 data/。"""
import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from chatworld import lobby_desks, lobby_notes, lobby_presence, lobby_profile, todos
from core import database


class _TempData(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        root = Path(self._dir.name)
        for patcher in (
            patch.dict("os.environ", {"HANNISHUB_DB_PATH": str(root / "test.db")}),
            patch.object(lobby_profile, "PROFILES_PATH", root / "profiles.json"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)


class TodoTest(_TempData):
    def test_schema_version(self):
        todos.list_todos("alice")
        with database.connect() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(database._MIGRATIONS))

    def test_progress_migration_and_append(self):
        todo_id = "1234567890abcdef"
        legacy = database._open(database.db_path())
        try:
            with patch.object(database, "_MIGRATIONS", database._MIGRATIONS[:7]):
                database._migrate(legacy)
            legacy.execute(
                "INSERT INTO todos(id, owner, title, created_at, updated_at) VALUES (?, 'alice', '发版', 1, 1)",
                (todo_id,),
            )
        finally:
            legacy.close()

        self.assertEqual(todos.list_todos("alice")[0]["progress"], [])
        for owner, text, status in (("bob", "等卡", 404), ("alice", " \n ", 400), ("alice", [], 400)):
            with self.subTest(owner=owner, text=text), self.assertRaises(HTTPException) as ctx:
                todos.add_progress(owner, todo_id, text)
            self.assertEqual(ctx.exception.status_code, status)

        first = todos.add_progress("alice", todo_id, "  等卡\x00 ")
        updates = ["等待狗头", "已到货"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            entries = list(pool.map(lambda text: todos.add_progress("alice", todo_id, text), updates))
        saved = todos.update_todo("alice", todo_id, {"note": "发布步骤", "done": True})
        self.assertEqual(first["text"], "等卡")
        self.assertEqual(saved["progress"][0], first)
        self.assertCountEqual(saved["progress"][1:], entries)
        self.assertEqual(todos.list_todos("alice")[0]["progress"], saved["progress"])
        self.assertLessEqual(first["created_at"], entries[0]["created_at"])
        self.assertEqual(todos.list_todos("bob"), [])
        self.assertEqual(todos.clear_completed("alice"), 1)
        self.assertEqual(todos.list_todos("alice"), [])

    def test_create_and_isolation(self):
        a = todos.create_todo("alice", {"title": "  写周报\n", "priority": 3, "due_date": "2026-11-20", "list": "工作"})
        self.assertEqual(a["title"], "写周报")
        self.assertEqual((a["priority"], a["due_date"], a["list"], a["done"]), (3, "2026-11-20", "工作", False))
        todos.create_todo("bob", {"title": "bob 的事"})
        self.assertEqual([t["title"] for t in todos.list_todos("alice")], ["写周报"])
        self.assertEqual([t["title"] for t in todos.list_todos("bob")], ["bob 的事"])
        # 别人的待办：改、删都按不存在处理
        with self.assertRaises(HTTPException) as ctx:
            todos.update_todo("bob", a["id"], {"done": True})
        self.assertEqual(ctx.exception.status_code, 404)
        with self.assertRaises(HTTPException):
            todos.delete_todo("bob", a["id"])
        self.assertFalse(todos.list_todos("alice")[0]["done"])

    def test_validation(self):
        for payload in (
            {"title": "   "},
            {"title": "x", "priority": 5},
            {"title": "x", "priority": True},
            {"title": "x", "due_date": "2026-13-01"},
            {"title": "x", "done": "yes"},
            {"title": "x", "subtasks": [{"id": "bad id!", "title": "a"}]},
            {"title": "x", "subtasks": [{"id": "s1", "title": ""}]},
            {"title": "x", "subtasks": [{"id": f"s{i}", "title": "a"} for i in range(todos.MAX_SUBTASKS + 1)]},
            {"title": "x", "sort": float("nan")},
        ):
            with self.subTest(payload=payload), self.assertRaises(HTTPException) as ctx:
                todos.create_todo("alice", payload)
            self.assertEqual(ctx.exception.status_code, 400)
        for over in (
            {"title": "a" * (todos.MAX_TITLE + 1)},
            {"title": "ok", "note": "n" * (todos.MAX_NOTE + 1)},
            {"title": "ok", "list": "清" * (todos.MAX_LIST + 1)},
            {"title": "ok", "priority": 0},
            {"title": "ok", "subtasks": [{"id": "s1", "title": "a"}, {"id": "s1", "title": "b"}]},
            {"title": "ok", "dueDate": "2026-12-20"},
        ):
            with self.subTest(over=over), self.assertRaises(HTTPException) as ctx:
                todos.create_todo("alice", over)
            self.assertEqual(ctx.exception.status_code, 400)
        cleaned = todos.create_todo("alice", {"title": "a" * todos.MAX_TITLE, "note": "第一行\n第二行\x00", "list": "清" * todos.MAX_LIST})
        self.assertEqual(len(cleaned["title"]), todos.MAX_TITLE)
        self.assertEqual(cleaned["note"], "第一行\n第二行")
        self.assertEqual(len(cleaned["list"]), todos.MAX_LIST)

    def test_update_done_subtasks(self):
        t = todos.create_todo("alice", {"title": "发版"})
        done = todos.update_todo("alice", t["id"], {"done": True, "subtasks": [{"id": "s1", "title": "打标签", "done": True}]})
        self.assertTrue(done["done"])
        self.assertIsNotNone(done["done_at"])
        self.assertEqual(done["subtasks"], [{"id": "s1", "title": "打标签", "done": True}])
        undone = todos.update_todo("alice", t["id"], {"done": False, "my_day": "2026-11-14"})
        self.assertFalse(undone["done"])
        self.assertIsNone(undone["done_at"])
        self.assertEqual(undone["my_day"], "2026-11-14")
        with self.assertRaises(HTTPException):
            todos.update_todo("alice", "../etc", {"done": True})

    def test_reorder_clear_purge(self):
        ids = [todos.create_todo("alice", {"title": f"任务{i}", "list": "A" if i < 2 else "B"})["id"] for i in range(4)]
        bob = todos.create_todo("bob", {"title": "bob"})["id"]
        # 交换第 0、1 条；混入别人的编号被忽略
        result = todos.reorder("alice", [ids[1], ids[0], bob])
        self.assertEqual([t["id"] for t in result], [ids[1], ids[0], ids[2], ids[3]])
        with self.assertRaises(HTTPException):
            todos.reorder("alice", ["not-an-id"])
        for i in (0, 2, 3):
            todos.update_todo("alice", ids[i], {"done": True})
        self.assertEqual(todos.clear_completed("alice", "B"), 2)
        self.assertEqual(todos.clear_completed("alice"), 1)
        self.assertEqual([t["id"] for t in todos.list_todos("alice")], [ids[1]])
        self.assertEqual(len(todos.list_todos("bob")), 1)
        todos.purge_user("alice")
        self.assertEqual(todos.list_todos("alice"), [])
        self.assertEqual(len(todos.list_todos("bob")), 1)

    def test_spaces_default_migration_and_isolation(self):
        # 分区功能上线前的旧待办（space 为空）在首次读取时归入自动创建的「工作」分区
        with database.connect() as conn:
            conn.execute(
                "INSERT INTO todos(id, owner, title, created_at, updated_at) VALUES ('aaaaaaaaaaaaaaaa', 'alice', '旧任务', 1, 1)",
            )
        data = todos.overview("alice")
        self.assertEqual([s["name"] for s in data["spaces"]], ["工作"])
        work = data["spaces"][0]["id"]
        self.assertEqual(data["todos"][0]["space"], work)
        self.assertEqual(len(todos.list_spaces("alice")), 1, "重复读取不应再建默认分区")

        study = todos.create_space("alice", {"name": "  学习 "})
        self.assertEqual(study["name"], "学习")
        self.assertEqual([s["name"] for s in todos.list_spaces("alice")], ["工作", "学习"])
        for bad in ({"name": ""}, {"name": "学习"}, {"name": "工作"}):
            with self.assertRaises(HTTPException):
                todos.create_space("alice", bad)
        with self.assertRaises(HTTPException) as ctx:
            todos.create_space("alice", {"name": "长" * 30})
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(len(todos.create_space("alice", {"name": "长" * todos.MAX_SPACE_NAME})["name"]), todos.MAX_SPACE_NAME)

        # 新建未指定分区时进第一个分区；可指定分区或改到另一个分区；别人的分区不可用
        default = todos.create_todo("alice", {"title": "写周报"})
        self.assertEqual(default["space"], work)
        reading = todos.create_todo("alice", {"title": "读论文", "space": study["id"]})
        self.assertEqual(reading["space"], study["id"])
        bob_space = todos.list_spaces("bob")[0]["id"]
        for payload in ({"title": "x", "space": bob_space}, {"title": "x", "space": "../etc"}, {"title": "x", "space": 3}):
            with self.assertRaises(HTTPException):
                todos.create_todo("alice", payload)
        with self.assertRaises(HTTPException):
            todos.update_todo("alice", default["id"], {"space": bob_space})
        self.assertEqual(todos.update_todo("alice", default["id"], {"space": study["id"]})["space"], study["id"])

        # 重命名、重名、别人的分区
        self.assertEqual(todos.rename_space("alice", study["id"], {"name": "读书"})["name"], "读书")
        with self.assertRaises(HTTPException):
            todos.rename_space("alice", study["id"], {"name": "工作"})
        with self.assertRaises(HTTPException):
            todos.rename_space("bob", study["id"], {"name": "偷改"})
        self.assertEqual(todos.rename_space("alice", study["id"], {"name": "读书"})["name"], "读书", "改成自己的原名允许")

        # 排序：列出的在前，未列出的保持相对顺序，别人的编号被忽略
        spaces = todos.list_spaces("alice")
        ids = [s["id"] for s in spaces]
        reordered = todos.reorder_spaces("alice", [ids[2], bob_space, ids[0]])
        self.assertEqual([s["id"] for s in reordered], [ids[2], ids[0], ids[1]])
        with self.assertRaises(HTTPException):
            todos.reorder_spaces("alice", ["bad"])

        # 删除：有待办时必须选择去向；移动或一并删除；至少保留一个分区
        with self.assertRaises(HTTPException) as caught:
            todos.delete_space("alice", study["id"])
        self.assertIn("2 条待办", caught.exception.detail)
        with self.assertRaises(HTTPException):
            todos.delete_space("alice", study["id"], move_to=study["id"])
        with self.assertRaises(HTTPException):
            todos.delete_space("alice", study["id"], move_to=bob_space)
        result = todos.delete_space("alice", study["id"], move_to=work)
        self.assertEqual(result["moved"], 2)
        self.assertTrue(all(t["space"] == work for t in todos.list_todos("alice")))
        long_space = ids[2]
        todos.create_todo("alice", {"title": "临时", "space": long_space})
        result = todos.delete_space("alice", long_space, delete_todos=True)
        self.assertEqual(result["deleted"], 1)
        self.assertEqual([s["id"] for s in result["spaces"]], [work])
        with self.assertRaises(HTTPException):
            todos.delete_space("alice", work, delete_todos=True)
        with self.assertRaises(HTTPException):
            todos.delete_space("bob", work, delete_todos=True)
        self.assertEqual(len(todos.list_todos("alice")), 3)

        # 只清理某个分区的已完成；删除账号时一并清理分区
        other = todos.create_space("alice", {"name": "生活"})
        done_here = todos.create_todo("alice", {"title": "买菜", "space": other["id"], "done": True})
        todos.update_todo("alice", default["id"], {"done": True})
        self.assertEqual(todos.clear_completed("alice", space=other["id"]), 1)
        self.assertNotIn(done_here["id"], [t["id"] for t in todos.list_todos("alice")])
        self.assertEqual(sum(t["done"] for t in todos.list_todos("alice")), 1)
        todos.purge_user("alice")
        with database.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM todo_spaces WHERE owner = 'alice'").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM todo_spaces WHERE owner = 'bob'").fetchone()[0], 1)

    def test_space_limit(self):
        with patch.object(todos, "MAX_SPACES", 2):
            todos.create_space("alice", {"name": "学习"})
            with self.assertRaises(HTTPException):
                todos.create_space("alice", {"name": "生活"})

    def test_limit(self):
        with patch.object(todos, "MAX_TODOS", 2):
            todos.create_todo("alice", {"title": "1"})
            todos.create_todo("alice", {"title": "2"})
            with self.assertRaises(HTTPException):
                todos.create_todo("alice", {"title": "3"})
            todos.create_todo("bob", {"title": "别人不受影响"})

    def test_status_migration_lifecycle_and_progress(self):
        todo_id = "abcdef1234567890"
        legacy = database._open(database.db_path())
        try:
            with patch.object(database, "_MIGRATIONS", database._MIGRATIONS[:8]):
                database._migrate(legacy)
            legacy.execute(
                "INSERT INTO todos(id, owner, title, created_at, updated_at) VALUES (?, 'alice', '旧任务', 1, 1)",
                (todo_id,),
            )
        finally:
            legacy.close()

        # 旧库升级后默认待开始
        migrated = todos.list_todos("alice")[0]
        self.assertEqual(migrated["status"], "not_started")

        # 仅允许四个状态：not_started / in_progress / blocked / done
        for bad in ("waiting", "paused", "", 123):
            with self.subTest(bad=bad), self.assertRaises(HTTPException) as ctx:
                todos.update_todo("alice", todo_id, {"status": bad})
            self.assertEqual(ctx.exception.status_code, 400)

        # 不变量：done=true 当且仅当 status="done"
        blocked = todos.update_todo("alice", todo_id, {"status": "blocked"})
        self.assertEqual(blocked["status"], "blocked")
        finished = todos.update_todo("alice", todo_id, {"done": True})
        self.assertTrue(finished["done"])
        self.assertEqual(finished["status"], "done")
        self.assertIsNotNone(finished["completed_at"])
        reopened = todos.update_todo("alice", todo_id, {"done": False})
        self.assertFalse(reopened["done"])
        self.assertEqual(reopened["status"], "not_started")
        self.assertIsNone(reopened["completed_at"])

        # 仅追加进度文字不自动改变状态；显式传入 status 或 done 则原子同步更新
        res1 = todos.add_progress_with_status("alice", todo_id, "等待依赖修复")
        self.assertEqual(res1["status"], "not_started")
        self.assertEqual(todos.list_todos("alice")[0]["status"], "not_started")

        with self.assertRaises(HTTPException) as ctx:
            todos.add_progress_with_status("alice", todo_id, "非法状态", status="invalid")
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(len(todos.list_todos("alice")[0]["progress"]), 1)

        res2 = todos.add_progress_with_status("alice", todo_id, "依赖就绪，开始运行", status="in_progress")
        self.assertEqual(res2["status"], "in_progress")
        self.assertFalse(res2["done"])
        res3 = todos.add_progress_with_status("alice", todo_id, "实验跑通并归档", done=True)
        self.assertTrue(res3["done"])
        self.assertIsNotNone(res3["done_at"])
        self.assertIsNotNone(res3["completed_at"])
        self.assertEqual(res3["status"], "done")
        latest = todos.list_todos("alice")[0]
        self.assertEqual(latest["status"], "done")
        self.assertTrue(latest["done"])
        self.assertEqual([p["text"] for p in latest["progress"]], ["等待依赖修复", "依赖就绪，开始运行", "实验跑通并归档"])


class DeskTest(_TempData):
    def test_claim_switch_release(self):
        lobby_profile.save_profile("alice", {"name": "爱丽丝", "avatar": None})
        state = lobby_desks.claim("alice", "desk-2")
        self.assertEqual(state, {"desks": {"desk-2": {"name": "爱丽丝", "mine": True}}, "mine": "desk-2"})
        # 别人看到的是显示名字，不是登录用户名
        self.assertEqual(lobby_desks.desk_state("bob"), {"desks": {"desk-2": {"name": "爱丽丝", "mine": False}}, "mine": None})
        with self.assertRaises(HTTPException) as ctx:
            lobby_desks.claim("bob", "desk-2")
        self.assertEqual(ctx.exception.status_code, 409)
        # 换工位：原来的自动退还
        state = lobby_desks.claim("alice", "desk-5")
        self.assertEqual(list(state["desks"]), ["desk-5"])
        self.assertEqual(lobby_desks.claim("bob", "desk-2")["mine"], "desk-2")
        self.assertEqual(lobby_desks.release("alice")["mine"], None)
        self.assertEqual(list(lobby_desks.desk_state("alice")["desks"]), ["desk-2"])
        lobby_desks.purge_user("bob")
        self.assertEqual(lobby_desks.desk_state("alice")["desks"], {})

    def test_invalid_desk(self):
        for desk in ("desk-0", f"desk-{lobby_desks.DESK_COUNT + 1}", "../x", 3, None):
            with self.subTest(desk=desk), self.assertRaises(HTTPException) as ctx:
                lobby_desks.claim("alice", desk)
            self.assertEqual(ctx.exception.status_code, 400)


class NotesTest(_TempData):
    def test_post_list_and_isolation(self):
        lobby_profile.save_profile("alice", {"name": "阿丽"})
        note = lobby_notes.post_note("alice", {"text": "  午饭\x07一起？\n\n\n几点  ", "color": "pink"})
        self.assertEqual((note["text"], note["color"], note["mine"], note["name"]), ("午饭一起？\n\n几点", "pink", True, "阿丽"))
        lobby_notes.post_note("bob", {"text": "x" * 500, "color": "rainbow"})
        state = lobby_notes.list_notes("alice")
        self.assertFalse(state["can_moderate"])
        self.assertEqual([n["mine"] for n in state["notes"]], [False, True])
        bob = state["notes"][0]
        self.assertEqual((len(bob["text"]), bob["color"]), (lobby_notes.MAX_TEXT, "yellow"))
        self.assertNotIn("owner", bob)

    def test_rate_limit_and_empty(self):
        lobby_notes.post_note("alice", {"text": "一"})
        with self.assertRaises(HTTPException) as ctx:
            lobby_notes.post_note("alice", {"text": "二"})
        self.assertEqual(ctx.exception.status_code, 429)
        with self.assertRaises(HTTPException) as ctx:
            lobby_notes.post_note("bob", {"text": " \n "})
        self.assertEqual(ctx.exception.status_code, 400)

    def test_delete_rules(self):
        a = lobby_notes.post_note("alice", {"text": "a"})
        b = lobby_notes.post_note("bob", {"text": "b"})
        with self.assertRaises(HTTPException) as ctx:
            lobby_notes.delete_note("alice", b["id"])
        self.assertEqual(ctx.exception.status_code, 404)
        lobby_notes.delete_note("alice", a["id"])
        self.assertTrue(lobby_notes.list_notes("lihan")["can_moderate"])
        lobby_notes.delete_note("lihan", b["id"])
        self.assertEqual(lobby_notes.list_notes("alice")["notes"], [])

    def test_purge_and_cap(self):
        with patch.object(lobby_notes, "POST_INTERVAL_SECONDS", 0), patch.object(lobby_notes, "MAX_NOTES", 3):
            for i in range(3):
                lobby_notes.post_note("alice", {"text": f"a{i}"})
            lobby_notes.post_note("bob", {"text": "b"})
            self.assertEqual([n["text"] for n in lobby_notes.list_notes("x")["notes"]], ["b", "a2", "a1"])
        lobby_notes.purge_user("alice")
        self.assertEqual([n["text"] for n in lobby_notes.list_notes("x")["notes"]], ["b"])


class _FakeSocket:
    def __init__(self):
        self.sent = []


class PresenceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = lobby_presence.LobbyPresence()

    def _join(self, username):
        conn = lobby_presence.Connection(websocket=_FakeSocket(), username=username)
        self.hub._attach(conn, {"name": username, "avatar": None})
        return conn

    @staticmethod
    def _drain(conn):
        items = []
        while not conn.queue.empty():
            items.append(json.loads(conn.queue.get_nowait()))
        return items

    async def test_pose_and_emote(self):
        a, b = self._join("alice"), self._join("bob")
        self.hub._handle_state(a, {"room": "hall", "x": 10, "y": 20, "dir": "up", "moving": False, "pose": "sit"})
        msgs = self._drain(b)
        self.assertEqual(msgs[0]["type"], "player")
        self.assertEqual(msgs[0]["player"]["pose"], "sit")
        # 未知姿势按站立处理
        self.hub._handle_state(a, {"room": "hall", "x": 10, "y": 20, "dir": "up", "moving": False, "pose": "fly"})
        self.assertEqual(self._drain(b)[0]["pose"], "")
        self.hub._handle_emote(a, {"key": "coffee"})
        self.hub._handle_emote(a, {"key": "coffee"})  # 限速：0.5 秒内第二次丢弃
        self.hub._handle_emote(a, {"key": "<script>"})
        msgs = self._drain(b)
        self.assertEqual(msgs, [{"type": "emote", "id": self.hub.members["alice"].id, "key": "coffee"}])
        self.assertEqual(self._drain(a), [])

    async def test_emote_not_from_private_room(self):
        a, b = self._join("alice"), self._join("bob")
        self.hub._handle_state(a, {"room": "room"})
        self.hub._handle_emote(a, {"key": "wave"})
        self.assertEqual(self._drain(b), [])

    async def test_notify_desks_reaches_everyone(self):
        a, b = self._join("alice"), self._join("bob")
        self.hub.notify_desks()
        self.assertEqual(self._drain(a), [{"type": "desks"}])
        self.assertEqual(self._drain(b), [{"type": "desks"}])
        self.hub.notify_all("notes")
        self.assertEqual(self._drain(a), [{"type": "notes"}])
        await asyncio.sleep(0)

    async def test_say(self):
        a, b = self._join("alice"), self._join("bob")
        self.hub._handle_state(a, {"room": "hall", "x": 10, "y": 20, "dir": "down", "moving": False})
        self._drain(b)
        self.hub._handle_say(a, {"text": "  你好\n\x1b[31m 大家  " + "长" * 100})
        self.hub._handle_say(a, {"text": "太快了"})  # 限速丢弃
        self.hub._handle_say(a, {"text": 42})
        msgs = self._drain(b)
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]["type"], "say")
        self.assertTrue(msgs[0]["text"].startswith("你好 [31m 大家 长"))
        self.assertEqual(len(msgs[0]["text"]), lobby_presence.MAX_SAY_CHARS)
        self.assertEqual(self._drain(a), [])
        # 私有房间里说话不广播
        a.say_at = 0
        self.hub._handle_state(a, {"room": "room"})
        self._drain(b)
        self.hub._handle_say(a, {"text": "悄悄话"})
        self.assertEqual(self._drain(b), [])


if __name__ == "__main__":
    unittest.main()
