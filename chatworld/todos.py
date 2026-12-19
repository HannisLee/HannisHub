"""工位待办：每个账号自己的上班待办清单，存入 SQLite（core/database.py 的 todos 表），按 owner 隔离。

字段与口径：
- title 标题（必填，去空白后非空，最多 200 字）、note 备注（最多 4000 字）、list 所属清单（最多 24 字，空为「未分类」）
- priority 优先级（严格整数 1–3）：3=P0（高）/ 2=P1（默认）/ 1=P2（低）
- due_date 截止日期 YYYY-MM-DD（空字符串清除）；my_day 加入「今天」的日期 YYYY-MM-DD（空字符串清除）；my_day_set_at 记录 my_day 设定/变更时间
- done 与 status 保持严格不变量：done=true 当且仅当 status="done"；status 枚举为 not_started / in_progress / blocked / done
- created_at / updated_at / completed_at（与兼容字段 done_at）/ my_day_set_at 均以 ISO 8601（带 +08:00 时区偏移）返回
- subtasks 子任务 [{id, title, done}]（最多 50 个且 id 不重复）
- progress 进度记录 [{id, text, created_at, updated_at}]，按添加顺序从旧到新保存，支持追加、编辑与删除
- 只读计算字段：is_overdue、overdue_days、days_until_due、carried_days、computed_as_of（基准日取 today 参数，默认 Asia/Shanghai 当天）
- sort 手动排序值（越小越靠前），新建的排在最后
- space 所属分区编号（todo_spaces 表）；分区之间的待办互相独立，新建未指定分区时放入第一个分区

分区（todo_spaces）：每个账号至少一个，首次读取时自动创建默认分区「工作」，并把没有分区或分区已不存在的待办归入第一个分区。
分区名最多 12 字、同一账号内不重名，最多 20 个；删除分区时需指定把其中的待办移到哪个分区，或明确一并删除。
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from core.database import connect, set_user_setting, transaction

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

MAX_TITLE = 200
MAX_NOTE = 4000
MAX_LIST = 24
MAX_SUBTASKS = 50
MAX_PROGRESS_TEXT = 1000
MAX_TODOS = 2000
MAX_BATCH_UPDATE = 50

DEFAULT_PRIORITY = 2
VALID_PRIORITIES = (1, 2, 3)
DEFAULT_STATUS = "not_started"
OPEN_STATUSES = ("not_started", "in_progress", "blocked")
VALID_STATUSES = ("not_started", "in_progress", "blocked", "done")

SUBTASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
TODO_ID = re.compile(r"^[a-f0-9]{16}$")
PROGRESS_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SPACE_ID = re.compile(r"^[a-f0-9]{12}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MAX_SPACE_NAME = 12
MAX_SPACES = 20
DEFAULT_SPACE_NAME = "工作"
FIELDS = ("title", "note", "list", "priority", "due_date", "my_day", "done", "status", "subtasks", "sort", "space")
VALID_FIELD_SET = frozenset(FIELDS)
API_TOKEN_KEY = "todo_api_token"
API_TOKEN_PREFIX = "htodo_"


class TodoFieldError(HTTPException):
    """字段级 400 校验错误：兼容 HTTPException，同时携带 field / error 供客户端定位。"""

    def __init__(self, field: str, message: str):
        self.field = field
        self.message = message
        super().__init__(status_code=400, detail=f"{field}: {message}")


def _iso_time(value: Any) -> str | None:
    """将 Unix 时间戳或 ISO 字符串格式化为带 +08:00 偏移的 ISO 8601 字符串。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=SHANGHAI_TZ).isoformat(timespec="seconds")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=SHANGHAI_TZ)
            else:
                dt = dt.astimezone(SHANGHAI_TZ)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            try:
                return datetime.fromtimestamp(float(text), tz=SHANGHAI_TZ).isoformat(timespec="seconds")
            except ValueError:
                return text
    return None


def _shanghai_today() -> date:
    return datetime.now(SHANGHAI_TZ).date()


def _parse_as_of(today: str | None = None) -> date:
    if today is None or not str(today).strip():
        return _shanghai_today()
    iso = _date(today, "today")
    return date.fromisoformat(iso)


def _clean_text(value: object, field: str, limit: int, *, multiline: bool = False) -> str:
    """校验字符串类型、去除控制字符（备注/进度保留换行与制表符），超长一律 400 不静默截断。"""
    if not isinstance(value, str):
        raise TodoFieldError(field, "必须为字符串")
    allowed = "\n\t" if multiline else ""
    text = "".join(ch for ch in value if ch.isprintable() or ch in allowed)
    if not multiline:
        text = " ".join(text.split())
    text = text.strip()
    if len(text) > limit:
        raise TodoFieldError(field, f"长度不能超过 {limit} 字（当前 {len(text)} 字）")
    return text


def _title(value: object, field: str = "title") -> str:
    title = _clean_text(value, field, MAX_TITLE)
    if not title:
        raise TodoFieldError(field, "请填写待办内容")
    return title


def _date(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise TodoFieldError(field, "日期必须为 YYYY-MM-DD 字符串或空字符串")
    text = value.strip()
    if not text:
        return ""
    if not ISO_DATE_RE.match(text):
        raise TodoFieldError(field, "日期格式应为 YYYY-MM-DD")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise TodoFieldError(field, "日期格式应为 YYYY-MM-DD") from exc


def _priority(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in VALID_PRIORITIES:
        raise TodoFieldError("priority", "优先级应为整数 1、2 或 3（3=P0 高，2=P1 默认，1=P2 低）")
    return value


def _status(value: object) -> str:
    if not isinstance(value, str) or value not in VALID_STATUSES:
        raise TodoFieldError("status", "执行状态应为 not_started、in_progress、blocked 或 done")
    return value


def _subtasks(value: object) -> str:
    if not isinstance(value, list):
        raise TodoFieldError("subtasks", "子任务必须为数组")
    if len(value) > MAX_SUBTASKS:
        raise TodoFieldError("subtasks", f"子任务最多 {MAX_SUBTASKS} 个")
    items = []
    seen_ids: set[str] = set()
    for idx, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise TodoFieldError(f"subtasks[{idx}]", "子任务格式不正确")
        sid = raw.get("id")
        if not isinstance(sid, str) or not SUBTASK_ID.match(sid):
            raise TodoFieldError(f"subtasks[{idx}].id", "子任务编号不正确")
        if sid in seen_ids:
            raise TodoFieldError(f"subtasks[{idx}].id", f"子任务编号重复：{sid}")
        seen_ids.add(sid)
        done_val = raw.get("done", False)
        if not isinstance(done_val, bool):
            raise TodoFieldError(f"subtasks[{idx}].done", "子任务完成状态应为布尔值")
        items.append({"id": sid, "title": _title(raw.get("title"), f"subtasks[{idx}].title"), "done": done_val})
    return json.dumps(items, ensure_ascii=False)


def _sort(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) > 1e12:
        raise TodoFieldError("sort", "排序值不正确")
    return float(value)


def _progress_text(value: object, field: str = "text") -> str:
    text = _clean_text(value, field, MAX_PROGRESS_TEXT, multiline=True)
    if not text:
        raise TodoFieldError(field, "请填写进度内容")
    return text


def _normalize(payload: dict[str, Any]) -> dict[str, Any]:
    """校验请求中出现的字段（拒绝未知字段），返回要写入数据库的列。"""
    if not isinstance(payload, dict):
        raise TodoFieldError("body", "请求格式不正确")
    unknown = [key for key in payload if key not in VALID_FIELD_SET]
    if unknown:
        first = unknown[0]
        raise TodoFieldError(first, f"不支持的字段：{', '.join(unknown)}")
    columns: dict[str, Any] = {}
    if "title" in payload:
        columns["title"] = _title(payload["title"])
    if "note" in payload:
        columns["note"] = _clean_text(payload["note"], "note", MAX_NOTE, multiline=True)
    if "list" in payload:
        columns["list"] = _clean_text(payload["list"], "list", MAX_LIST)
    if "priority" in payload:
        columns["priority"] = _priority(payload["priority"])
    if "due_date" in payload:
        columns["due_date"] = _date(payload["due_date"], "due_date")
    if "my_day" in payload:
        columns["my_day"] = _date(payload["my_day"], "my_day")
    if "done" in payload:
        if not isinstance(payload["done"], bool):
            raise TodoFieldError("done", "完成状态应为布尔值")
        columns["done"] = payload["done"]
    if "status" in payload:
        columns["status"] = _status(payload["status"])
    if "subtasks" in payload:
        columns["subtasks"] = _subtasks(payload["subtasks"])
    if "sort" in payload:
        columns["sort"] = _sort(payload["sort"])
    if "space" in payload:
        # 是否属于当前账号在写入前由 _check_space 校验
        if not isinstance(payload["space"], str) or not SPACE_ID.match(payload["space"]):
            raise TodoFieldError("space", "分区不存在")
        columns["space"] = payload["space"]
    return columns


def _resolve_done_status(
    *,
    cur_done: bool,
    cur_status: str,
    cur_done_at: Any,
    done_arg: bool | None,
    status_arg: str | None,
    now: float,
) -> tuple[bool, str, Any]:
    """统一计算 done、status、done_at，严格保持不变量：done=True 当且仅当 status='done'。"""
    if done_arg is not None and status_arg is not None:
        if done_arg and status_arg != "done":
            raise TodoFieldError("status", "done 为 true 时 status 必须为 done")
        if not done_arg and status_arg == "done":
            raise TodoFieldError("status", "done 为 false 时 status 不能为 done")

    if done_arg is True or status_arg == "done":
        return True, "done", (cur_done_at if cur_done_at is not None else now)

    if done_arg is False:
        next_status = status_arg if status_arg is not None else DEFAULT_STATUS
        return False, next_status, None

    if status_arg is not None:
        # status_arg 为 not_started / in_progress / blocked：若原为已完成则恢复为未完成并清空 completed_at
        return False, status_arg, None

    # 未传入 done 与 status：保持现状并兜底不变量
    if cur_done:
        return True, "done", (cur_done_at if cur_done_at is not None else now)
    safe_status = cur_status if cur_status in OPEN_STATUSES else DEFAULT_STATUS
    return False, safe_status, None


def _normalize_progress_entries(raw_json: Any) -> list[dict[str, Any]]:
    try:
        items = json.loads(raw_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(items, list):
        return []
    normalized: list[dict[str, Any]] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        created_raw = entry.get("created_at")
        updated_raw = entry.get("updated_at", created_raw)
        normalized.append({
            "id": str(entry.get("id") or ""),
            "text": str(entry.get("text") or ""),
            "created_at": _iso_time(created_raw),
            "updated_at": _iso_time(updated_raw),
        })
    return normalized


def _public(row: Any, *, as_of: date | None = None) -> dict[str, Any]:
    ref_day = as_of or _shanghai_today()
    ref_str = ref_day.isoformat()
    keys = row.keys()
    done = bool(row["done"])
    raw_status = row["status"] if "status" in keys else DEFAULT_STATUS
    if done:
        status = "done"
    else:
        status = raw_status if raw_status in OPEN_STATUSES else DEFAULT_STATUS
    raw_priority = row["priority"]
    priority = raw_priority if raw_priority in VALID_PRIORITIES else DEFAULT_PRIORITY

    due_date = str(row["due_date"] or "")
    my_day = str(row["my_day"] or "")
    is_overdue = False
    overdue_days = 0
    days_until_due: int | None = None
    if due_date:
        try:
            due_d = date.fromisoformat(due_date)
            delta = (due_d - ref_day).days
            days_until_due = delta
            if not done and delta < 0:
                is_overdue = True
                overdue_days = -delta
        except ValueError:
            days_until_due = None

    carried_days = 0
    if not done and my_day:
        try:
            my_day_d = date.fromisoformat(my_day)
            if my_day_d < ref_day:
                carried_days = (ref_day - my_day_d).days
        except ValueError:
            carried_days = 0

    completed_iso = _iso_time(row["done_at"]) if done else None
    my_day_set_at = _iso_time(row["my_day_set_at"]) if "my_day_set_at" in keys else None

    return {
        "id": row["id"],
        "title": row["title"],
        "note": row["note"],
        "list": row["list"],
        "priority": priority,
        "due_date": due_date,
        "my_day": my_day,
        "my_day_set_at": my_day_set_at,
        "done": done,
        "done_at": completed_iso,
        "completed_at": completed_iso,
        "status": status,
        "subtasks": json.loads(row["subtasks"] or "[]"),
        "progress": _normalize_progress_entries(row["progress"] if "progress" in keys else "[]"),
        "sort": row["sort"],
        "space": row["space"],
        "created_at": _iso_time(row["created_at"]),
        "updated_at": _iso_time(row["updated_at"]),
        "is_overdue": is_overdue,
        "overdue_days": overdue_days,
        "days_until_due": days_until_due,
        "carried_days": carried_days,
        "computed_as_of": ref_str,
    }


def _check_id(todo_id: str) -> None:
    if not TODO_ID.match(todo_id or ""):
        raise HTTPException(status_code=404, detail="待办不存在")


def _space_public(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "sort": row["sort"],
        "created_at": _iso_time(row["created_at"]),
    }


def _ensure_spaces(conn: Any, owner: str) -> list[Any]:
    """保证账号至少有一个分区，并把无分区或分区已失效的待办归入第一个分区；返回按顺序排列的分区行。
    需在 transaction() 中调用。"""
    spaces = conn.execute("SELECT * FROM todo_spaces WHERE owner = ? ORDER BY sort, created_at", (owner,)).fetchall()
    if not spaces:
        now = time.time()
        conn.execute(
            "INSERT INTO todo_spaces(id, owner, name, sort, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
            (secrets.token_hex(6), owner, DEFAULT_SPACE_NAME, now, now),
        )
        spaces = conn.execute("SELECT * FROM todo_spaces WHERE owner = ? ORDER BY sort, created_at", (owner,)).fetchall()
    orphan = conn.execute(
        "SELECT 1 FROM todos WHERE owner = ? AND space NOT IN (SELECT id FROM todo_spaces WHERE owner = ?) LIMIT 1",
        (owner, owner),
    ).fetchone()
    if orphan:
        conn.execute(
            "UPDATE todos SET space = ? WHERE owner = ? AND space NOT IN (SELECT id FROM todo_spaces WHERE owner = ?)",
            (spaces[0]["id"], owner, owner),
        )
    return spaces


def _check_space(conn: Any, owner: str, space_id: str) -> None:
    if not conn.execute("SELECT 1 FROM todo_spaces WHERE id = ? AND owner = ?", (space_id, owner)).fetchone():
        raise TodoFieldError("space", "分区不存在")


def list_spaces(owner: str) -> list[dict[str, Any]]:
    """当前账号的分区（按顺序），没有时自动创建默认分区。"""
    with transaction() as conn:
        return [_space_public(row) for row in _ensure_spaces(conn, owner)]


def overview(owner: str, *, today: str | None = None) -> dict[str, Any]:
    """待办页面加载：分区与全部待办在同一事务中读取，保证每条待办的分区都存在。"""
    as_of = _parse_as_of(today)
    with transaction() as conn:
        spaces = _ensure_spaces(conn, owner)
        rows = conn.execute("SELECT * FROM todos WHERE owner = ? ORDER BY sort, created_at", (owner,)).fetchall()
    return {
        "spaces": [_space_public(row) for row in spaces],
        "todos": [_public(row, as_of=as_of) for row in rows],
        "computed_as_of": as_of.isoformat(),
    }


def list_todos(owner: str, *, today: str | None = None) -> list[dict[str, Any]]:
    """当前账号的全部待办，按手动排序、创建时间排列（筛选、分区与分组在前端完成）。"""
    return overview(owner, today=today)["todos"]


def query_overview(
    owner: str,
    *,
    space: str | None = None,
    done: bool | None = None,
    status: str | None = None,
    list_name: str | None = None,
    priority: int | None = None,
    q: str | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    """按条件筛选当前账号的待办，同时返回全部分区列表与计算基准日（供外部 PA / Skill 查询使用）。"""
    as_of = _parse_as_of(today)
    data = overview(owner, today=as_of.isoformat())
    spaces = data["spaces"]
    items = data["todos"]

    if space is not None and space.strip():
        target = space.strip()
        matched_ids = {
            s["id"] for s in spaces
            if s["id"] == target or s["name"].casefold() == target.casefold()
        }
        items = [t for t in items if t["space"] in matched_ids]

    if done is not None:
        items = [t for t in items if t["done"] is done]

    if status is not None and status.strip():
        valid_status = _status(status.strip())
        items = [t for t in items if t["status"] == valid_status]

    if list_name is not None:
        cleaned_list = _clean_text(list_name, "list", MAX_LIST)
        items = [t for t in items if t["list"] == cleaned_list]

    if priority is not None:
        valid_priority = _priority(priority)
        items = [t for t in items if t["priority"] == valid_priority]

    if today is not None and today.strip():
        today_str = as_of.isoformat()
        items = [
            t for t in items
            if not t["done"] and (
                (t["my_day"] and t["my_day"] <= today_str)
                or (t["due_date"] and t["due_date"] <= today_str)
            )
        ]

    if q is not None and q.strip():
        needle = q.strip().casefold()
        def _matches(todo: dict[str, Any]) -> bool:
            if needle in todo["title"].casefold() or needle in todo["note"].casefold() or needle in todo["list"].casefold():
                return True
            if any(needle in str(sub.get("title") or "").casefold() for sub in todo["subtasks"]):
                return True
            return any(needle in str(entry.get("text") or "").casefold() for entry in todo["progress"])
        items = [t for t in items if _matches(t)]

    return {"spaces": spaces, "todos": items, "computed_as_of": as_of.isoformat()}


def get_todo(owner: str, todo_id: str, *, today: str | None = None) -> dict[str, Any]:
    """读取当前账号的单条待办详情。"""
    _check_id(todo_id)
    as_of = _parse_as_of(today)
    with connect() as conn:
        row = conn.execute("SELECT * FROM todos WHERE id = ? AND owner = ?", (todo_id, owner)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="待办不存在")
    return _public(row, as_of=as_of)


def _new_api_token() -> str:
    return f"{API_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def get_or_create_api_token(owner: str) -> str:
    """获取当前账号的待办 API 密钥；尚未生成时自动创建并持久化。"""
    with transaction() as conn:
        row = conn.execute(
            "SELECT value FROM user_settings WHERE owner = ? AND key = ?",
            (owner, API_TOKEN_KEY),
        ).fetchone()
        if row is not None and str(row["value"]).startswith(API_TOKEN_PREFIX):
            return str(row["value"])
        token = _new_api_token()
        conn.execute(
            "INSERT INTO user_settings(owner, key, value, updated_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(owner, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (owner, API_TOKEN_KEY, token, time.time()),
        )
        return token


def rotate_api_token(owner: str) -> str:
    """重新生成当前账号的待办 API 密钥，旧密钥立即失效。"""
    token = _new_api_token()
    set_user_setting(owner, API_TOKEN_KEY, token)
    return token


def resolve_api_token(token: str) -> str | None:
    """校验待办 API 密钥并返回所属账号；无效时返回 None。"""
    if not isinstance(token, str) or not token.startswith(API_TOKEN_PREFIX):
        return None
    with connect() as conn:
        rows = conn.execute("SELECT owner, value FROM user_settings WHERE key = ?", (API_TOKEN_KEY,)).fetchall()
    for row in rows:
        if hmac.compare_digest(str(row["value"]), token):
            return str(row["owner"])
    return None


def create_todo(owner: str, payload: dict[str, Any], *, today: str | None = None) -> dict[str, Any]:
    as_of = _parse_as_of(today)
    columns = _normalize(payload)
    if "title" not in columns:
        raise TodoFieldError("title", "请填写待办内容")
    now = time.time()
    done_bool, status_val, done_at_val = _resolve_done_status(
        cur_done=False,
        cur_status=DEFAULT_STATUS,
        cur_done_at=None,
        done_arg=columns.get("done"),
        status_arg=columns.get("status"),
        now=now,
    )
    my_day_val = columns.get("my_day", "")
    my_day_set_at = now if my_day_val else None
    todo_id = secrets.token_hex(8)
    with transaction() as conn:
        spaces = _ensure_spaces(conn, owner)
        if "space" in columns:
            _check_space(conn, owner, columns["space"])
        count, last = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(sort), 0) FROM todos WHERE owner = ?", (owner,),
        ).fetchone()
        if count >= MAX_TODOS:
            raise HTTPException(status_code=400, detail=f"待办最多 {MAX_TODOS} 条，请先清理已完成的待办")
        row = {
            "id": todo_id,
            "owner": owner,
            "title": columns["title"],
            "note": columns.get("note", ""),
            "list": columns.get("list", ""),
            "priority": columns.get("priority", DEFAULT_PRIORITY),
            "due_date": columns.get("due_date", ""),
            "my_day": my_day_val,
            "my_day_set_at": my_day_set_at,
            "done": int(done_bool),
            "done_at": done_at_val,
            "status": status_val,
            "subtasks": columns.get("subtasks", "[]"),
            "space": columns.get("space", spaces[0]["id"]),
            "sort": columns.get("sort", float(last) + 1),
            "created_at": now,
            "updated_at": now,
        }
        conn.execute(
            f"INSERT INTO todos({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()),
        )
        saved = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    return _public(saved, as_of=as_of)


def _apply_update_on_conn(
    conn: Any,
    owner: str,
    row: Any,
    columns: dict[str, Any],
    *,
    progress_text: str | None = None,
    now: float,
) -> Any:
    """在已有事务内对单条已校验记录执行更新，返回更新后的行。"""
    if "space" in columns:
        _check_space(conn, owner, columns["space"])

    updates: dict[str, Any] = {
        key: value for key, value in columns.items() if key not in {"done", "status"}
    }

    if "done" in columns or "status" in columns:
        done_bool, status_val, done_at_val = _resolve_done_status(
            cur_done=bool(row["done"]),
            cur_status=str(row["status"] or DEFAULT_STATUS),
            cur_done_at=row["done_at"],
            done_arg=columns.get("done"),
            status_arg=columns.get("status"),
            now=now,
        )
        updates["done"] = int(done_bool)
        updates["status"] = status_val
        updates["done_at"] = done_at_val

    if "my_day" in columns:
        next_my_day = columns["my_day"]
        if not next_my_day:
            updates["my_day_set_at"] = None
        elif next_my_day != row["my_day"] or row["my_day_set_at"] is None:
            updates["my_day_set_at"] = now

    if progress_text is not None:
        progress = json.loads(row["progress"] or "[]")
        progress.append({
            "id": secrets.token_hex(8),
            "text": progress_text,
            "created_at": now,
            "updated_at": now,
        })
        updates["progress"] = json.dumps(progress, ensure_ascii=False)

    if updates:
        updates["updated_at"] = now
        assignments = ", ".join(f"{key} = ?" for key in updates)
        conn.execute(
            f"UPDATE todos SET {assignments} WHERE id = ? AND owner = ?",
            (*updates.values(), row["id"], owner),
        )
    return conn.execute("SELECT * FROM todos WHERE id = ?", (row["id"],)).fetchone()


def update_todo(owner: str, todo_id: str, payload: dict[str, Any], *, today: str | None = None) -> dict[str, Any]:
    """修改待办的部分字段；保持 done 与 status 一致并刷新 updated_at。"""
    _check_id(todo_id)
    as_of = _parse_as_of(today)
    columns = _normalize(payload)
    now = time.time()
    with transaction() as conn:
        row = conn.execute("SELECT * FROM todos WHERE id = ? AND owner = ?", (todo_id, owner)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="待办不存在")
        saved = _apply_update_on_conn(conn, owner, row, columns, now=now)
    return _public(saved, as_of=as_of)


def add_progress_with_status(
    owner: str,
    todo_id: str,
    text: object,
    status: object = None,
    done: object = None,
) -> dict[str, Any]:
    """追加进度记录（可选同时修改执行状态或完成状态），由服务端记录时间并返回最新状态。"""
    _check_id(todo_id)
    next_status = _status(status) if status is not None else None
    if done is not None and not isinstance(done, bool):
        raise TodoFieldError("done", "完成状态应为布尔值")
    cleaned = _progress_text(text, "text")
    now = time.time()
    with transaction() as conn:
        row = conn.execute(
            "SELECT progress, status, done, done_at FROM todos WHERE id = ? AND owner = ?",
            (todo_id, owner),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="待办不存在")
        saved_done, saved_status, saved_done_at = _resolve_done_status(
            cur_done=bool(row["done"]),
            cur_status=str(row["status"] or DEFAULT_STATUS),
            cur_done_at=row["done_at"],
            done_arg=done,
            status_arg=next_status,
            now=now,
        )
        entry_raw = {"id": secrets.token_hex(8), "text": cleaned, "created_at": now, "updated_at": now}
        progress = json.loads(row["progress"] or "[]")
        progress.append(entry_raw)
        conn.execute(
            "UPDATE todos SET progress = ?, status = ?, done = ?, done_at = ?, updated_at = ? WHERE id = ? AND owner = ?",
            (json.dumps(progress, ensure_ascii=False), saved_status, int(saved_done), saved_done_at, now, todo_id, owner),
        )
    completed_iso = _iso_time(saved_done_at) if saved_done else None
    created_iso = _iso_time(now)
    return {
        "id": entry_raw["id"],
        "text": cleaned,
        "created_at": created_iso,
        "updated_at": created_iso,
        "status": saved_status,
        "done": saved_done,
        "done_at": completed_iso,
        "completed_at": completed_iso,
    }


def add_progress(owner: str, todo_id: str, text: object) -> dict[str, Any]:
    """追加进度记录，由服务端记录时间。"""
    result = add_progress_with_status(owner, todo_id, text)
    return {
        "id": result["id"],
        "text": result["text"],
        "created_at": result["created_at"],
        "updated_at": result["updated_at"],
    }


def update_progress(
    owner: str,
    todo_id: str,
    progress_id: str,
    payload: dict[str, Any],
    *,
    today: str | None = None,
) -> dict[str, Any]:
    """编辑指定进度记录的文本，刷新该条进度的 updated_at 与待办的 updated_at，返回更新后的待办。"""
    _check_id(todo_id)
    if not PROGRESS_ID.match(progress_id or ""):
        raise HTTPException(status_code=404, detail="进度记录不存在")
    if not isinstance(payload, dict):
        raise TodoFieldError("body", "请求格式不正确")
    unknown = [k for k in payload if k != "text"]
    if unknown:
        raise TodoFieldError(unknown[0], f"不支持的字段：{', '.join(unknown)}")
    cleaned = _progress_text(payload.get("text"), "text")
    as_of = _parse_as_of(today)
    now = time.time()
    with transaction() as conn:
        row = conn.execute("SELECT * FROM todos WHERE id = ? AND owner = ?", (todo_id, owner)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="待办不存在")
        progress = json.loads(row["progress"] or "[]")
        found = False
        for entry in progress:
            if isinstance(entry, dict) and str(entry.get("id") or "") == progress_id:
                entry["text"] = cleaned
                entry["updated_at"] = now
                if "created_at" not in entry:
                    entry["created_at"] = now
                found = True
                break
        if not found:
            raise HTTPException(status_code=404, detail="进度记录不存在")
        conn.execute(
            "UPDATE todos SET progress = ?, updated_at = ? WHERE id = ? AND owner = ?",
            (json.dumps(progress, ensure_ascii=False), now, todo_id, owner),
        )
        saved = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    return _public(saved, as_of=as_of)


def delete_progress(
    owner: str,
    todo_id: str,
    progress_id: str,
    *,
    today: str | None = None,
) -> dict[str, Any]:
    """删除指定进度记录，刷新待办 updated_at，返回更新后的待办。"""
    _check_id(todo_id)
    if not PROGRESS_ID.match(progress_id or ""):
        raise HTTPException(status_code=404, detail="进度记录不存在")
    as_of = _parse_as_of(today)
    now = time.time()
    with transaction() as conn:
        row = conn.execute("SELECT * FROM todos WHERE id = ? AND owner = ?", (todo_id, owner)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="待办不存在")
        progress = json.loads(row["progress"] or "[]")
        remaining = [e for e in progress if not (isinstance(e, dict) and str(e.get("id") or "") == progress_id)]
        if len(remaining) == len(progress):
            raise HTTPException(status_code=404, detail="进度记录不存在")
        conn.execute(
            "UPDATE todos SET progress = ?, updated_at = ? WHERE id = ? AND owner = ?",
            (json.dumps(remaining, ensure_ascii=False), now, todo_id, owner),
        )
        saved = conn.execute("SELECT * FROM todos WHERE id = ?", (todo_id,)).fetchone()
    return _public(saved, as_of=as_of)


def batch_update(owner: str, payload: dict[str, Any], *, today: str | None = None) -> dict[str, Any]:
    """原子批量更新待办：先全量校验，任一条非法则整批回滚返回 400；成功按传入顺序返回 updated。"""
    as_of = _parse_as_of(today)
    if not isinstance(payload, dict):
        raise TodoFieldError("body", "请求格式不正确")
    unknown_top = [k for k in payload if k != "items"]
    if unknown_top:
        raise TodoFieldError(unknown_top[0], f"不支持的字段：{', '.join(unknown_top)}")
    items = payload.get("items")
    if not isinstance(items, list) or len(items) == 0:
        raise TodoFieldError("items", "items 必须为非空数组")
    if len(items) > MAX_BATCH_UPDATE:
        raise TodoFieldError("items", f"单次最多批量更新 {MAX_BATCH_UPDATE} 条")

    # 阶段 1：结构与字段级全量校验（不写库）
    prepared: list[tuple[str, dict[str, Any], str | None]] = []
    seen_ids: set[str] = set()
    allowed_item_keys = {"id", "patch", "progress_text"}
    for idx, raw in enumerate(items):
        if not isinstance(raw, dict):
            raise TodoFieldError(f"items[{idx}]", "每项必须为对象")
        unknown_keys = [k for k in raw if k not in allowed_item_keys]
        if unknown_keys:
            raise TodoFieldError(f"items[{idx}].{unknown_keys[0]}", f"不支持的字段：{', '.join(unknown_keys)}")
        todo_id = raw.get("id")
        if not isinstance(todo_id, str) or not TODO_ID.match(todo_id):
            raise TodoFieldError(f"items[{idx}].id", f"第 {idx + 1} 条待办编号无效")
        if todo_id in seen_ids:
            raise TodoFieldError(f"items[{idx}].id", f"第 {idx + 1} 条待办编号重复：{todo_id}")
        seen_ids.add(todo_id)

        patch_raw = raw.get("patch")
        if patch_raw is None:
            columns: dict[str, Any] = {}
        elif not isinstance(patch_raw, dict):
            raise TodoFieldError(f"items[{idx}].patch", "patch 必须为对象")
        else:
            try:
                columns = _normalize(patch_raw)
            except TodoFieldError as exc:
                raise TodoFieldError(f"items[{idx}].patch.{exc.field}", f"第 {idx + 1} 条（{todo_id}）{exc.message}") from exc

        progress_text: str | None = None
        if "progress_text" in raw and raw["progress_text"] is not None:
            try:
                progress_text = _progress_text(raw["progress_text"], "progress_text")
            except TodoFieldError as exc:
                raise TodoFieldError(f"items[{idx}].progress_text", f"第 {idx + 1} 条（{todo_id}）{exc.message}") from exc

        prepared.append((todo_id, columns, progress_text))

    # 阶段 2：在单个事务中校验数据库存在性、分区与 done/status 一致性，再统一写入
    now = time.time()
    updated_items: list[dict[str, Any]] = []
    with transaction() as conn:
        rows_by_id: dict[str, Any] = {}
        for idx, (todo_id, columns, _) in enumerate(prepared):
            row = conn.execute("SELECT * FROM todos WHERE id = ? AND owner = ?", (todo_id, owner)).fetchone()
            if row is None:
                raise TodoFieldError(f"items[{idx}].id", f"第 {idx + 1} 条待办不存在：{todo_id}")
            if "space" in columns:
                try:
                    _check_space(conn, owner, columns["space"])
                except TodoFieldError as exc:
                    raise TodoFieldError(f"items[{idx}].patch.space", f"第 {idx + 1} 条（{todo_id}）{exc.message}") from exc
            if "done" in columns or "status" in columns:
                try:
                    _resolve_done_status(
                        cur_done=bool(row["done"]),
                        cur_status=str(row["status"] or DEFAULT_STATUS),
                        cur_done_at=row["done_at"],
                        done_arg=columns.get("done"),
                        status_arg=columns.get("status"),
                        now=now,
                    )
                except TodoFieldError as exc:
                    raise TodoFieldError(f"items[{idx}].patch.{exc.field}", f"第 {idx + 1} 条（{todo_id}）{exc.message}") from exc
            rows_by_id[todo_id] = row

        for todo_id, columns, progress_text in prepared:
            saved = _apply_update_on_conn(
                conn,
                owner,
                rows_by_id[todo_id],
                columns,
                progress_text=progress_text,
                now=now,
            )
            updated_items.append(_public(saved, as_of=as_of))

    return {"updated": updated_items, "computed_as_of": as_of.isoformat()}


def delete_todo(owner: str, todo_id: str) -> None:
    _check_id(todo_id)
    with connect() as conn:
        cursor = conn.execute("DELETE FROM todos WHERE id = ? AND owner = ?", (todo_id, owner))
    if cursor.rowcount == 0:
        raise HTTPException(status_code=404, detail="待办不存在")


def clear_completed(owner: str, list_name: str | None = None, space: str | None = None) -> int:
    """删除已完成的待办；给出 list_name 时只清理该清单，给出 space 时只清理该分区。返回删除条数。"""
    sql = "DELETE FROM todos WHERE owner = ? AND done = 1"
    params: list[Any] = [owner]
    if list_name is not None:
        sql += " AND list = ?"
        params.append(_clean_text(list_name, "list", MAX_LIST))
    if space is not None:
        sql += " AND space = ?"
        params.append(space)
    with connect() as conn:
        cursor = conn.execute(sql, params)
    return cursor.rowcount


def reorder(owner: str, ids: object) -> list[dict[str, Any]]:
    """按给定顺序重排（只重排列出的、属于自己的待办），返回全部待办。"""
    if not isinstance(ids, list) or len(ids) > MAX_TODOS or not all(isinstance(i, str) and TODO_ID.match(i) for i in ids):
        raise TodoFieldError("ids", "排序列表不正确")
    with transaction() as conn:
        mine = {row["id"]: row["sort"] for row in conn.execute("SELECT id, sort FROM todos WHERE owner = ?", (owner,))}
        listed = [i for i in dict.fromkeys(ids) if i in mine]
        # 被重排的条目复用它们原来占据的排序值，未列出的条目位置不变
        slots = sorted(mine[i] for i in listed)
        now = time.time()
        for todo_id, value in zip(listed, slots):
            conn.execute("UPDATE todos SET sort = ?, updated_at = ? WHERE id = ? AND owner = ?", (value, now, todo_id, owner))
    return list_todos(owner)


def _space_name(value: object) -> str:
    name = _clean_text(value, "name", MAX_SPACE_NAME)
    if not name:
        raise TodoFieldError("name", "请填写分区名称")
    return name


def _check_space_id(space_id: str) -> None:
    if not SPACE_ID.match(space_id or ""):
        raise HTTPException(status_code=404, detail="分区不存在")


def _ensure_unique_name(conn: Any, owner: str, name: str, exclude: str = "") -> None:
    rows = conn.execute("SELECT id, name FROM todo_spaces WHERE owner = ?", (owner,)).fetchall()
    if any(row["id"] != exclude and row["name"].casefold() == name.casefold() for row in rows):
        raise TodoFieldError("name", f"已有名为「{name}」的分区")


def create_space(owner: str, payload: dict[str, Any]) -> dict[str, Any]:
    """新建分区，排在最后。"""
    if not isinstance(payload, dict):
        raise TodoFieldError("body", "请求格式不正确")
    name = _space_name(payload.get("name"))
    with transaction() as conn:
        spaces = _ensure_spaces(conn, owner)
        if len(spaces) >= MAX_SPACES:
            raise HTTPException(status_code=400, detail=f"分区最多 {MAX_SPACES} 个")
        _ensure_unique_name(conn, owner, name)
        now = time.time()
        space_id = secrets.token_hex(6)
        conn.execute(
            "INSERT INTO todo_spaces(id, owner, name, sort, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (space_id, owner, name, max(row["sort"] for row in spaces) + 1, now, now),
        )
        saved = conn.execute("SELECT * FROM todo_spaces WHERE id = ?", (space_id,)).fetchone()
    return _space_public(saved)


def rename_space(owner: str, space_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _check_space_id(space_id)
    if not isinstance(payload, dict):
        raise TodoFieldError("body", "请求格式不正确")
    name = _space_name(payload.get("name"))
    with transaction() as conn:
        if not conn.execute("SELECT 1 FROM todo_spaces WHERE id = ? AND owner = ?", (space_id, owner)).fetchone():
            raise HTTPException(status_code=404, detail="分区不存在")
        _ensure_unique_name(conn, owner, name, exclude=space_id)
        conn.execute(
            "UPDATE todo_spaces SET name = ?, updated_at = ? WHERE id = ? AND owner = ?", (name, time.time(), space_id, owner),
        )
        saved = conn.execute("SELECT * FROM todo_spaces WHERE id = ?", (space_id,)).fetchone()
    return _space_public(saved)


def reorder_spaces(owner: str, ids: object) -> list[dict[str, Any]]:
    """按给定顺序排列分区；未列出的分区保持相对顺序排在后面。"""
    if not isinstance(ids, list) or len(ids) > MAX_SPACES or not all(isinstance(i, str) and SPACE_ID.match(i) for i in ids):
        raise TodoFieldError("ids", "分区排序列表不正确")
    with transaction() as conn:
        spaces = _ensure_spaces(conn, owner)
        mine = [row["id"] for row in spaces]
        listed = [i for i in dict.fromkeys(ids) if i in mine]
        ordered = listed + [i for i in mine if i not in listed]
        now = time.time()
        for index, space_id in enumerate(ordered, start=1):
            conn.execute("UPDATE todo_spaces SET sort = ?, updated_at = ? WHERE id = ? AND owner = ?", (index, now, space_id, owner))
        rows = conn.execute("SELECT * FROM todo_spaces WHERE owner = ? ORDER BY sort, created_at", (owner,)).fetchall()
    return [_space_public(row) for row in rows]


def delete_space(owner: str, space_id: str, move_to: str | None = None, delete_todos: bool = False) -> dict[str, Any]:
    """删除分区。分区里还有待办时必须给出 move_to（移到另一个分区）或 delete_todos=True（一并删除）。
    至少保留一个分区。返回剩余分区与移动、删除的条数。"""
    _check_space_id(space_id)
    with transaction() as conn:
        spaces = _ensure_spaces(conn, owner)
        if space_id not in {row["id"] for row in spaces}:
            raise HTTPException(status_code=404, detail="分区不存在")
        if len(spaces) <= 1:
            raise HTTPException(status_code=400, detail="至少保留一个分区")
        count = conn.execute("SELECT COUNT(*) FROM todos WHERE owner = ? AND space = ?", (owner, space_id)).fetchone()[0]
        moved = deleted = 0
        if count and move_to:
            if move_to == space_id or not SPACE_ID.match(move_to):
                raise TodoFieldError("move_to", "请选择另一个分区")
            _check_space(conn, owner, move_to)
            moved = conn.execute(
                "UPDATE todos SET space = ?, updated_at = ? WHERE owner = ? AND space = ?", (move_to, time.time(), owner, space_id),
            ).rowcount
        elif count and delete_todos:
            deleted = conn.execute("DELETE FROM todos WHERE owner = ? AND space = ?", (owner, space_id)).rowcount
        elif count:
            raise HTTPException(status_code=400, detail=f"分区里还有 {count} 条待办，请选择移到哪个分区或一并删除")
        conn.execute("DELETE FROM todo_spaces WHERE id = ? AND owner = ?", (space_id, owner))
        rows = conn.execute("SELECT * FROM todo_spaces WHERE owner = ? ORDER BY sort, created_at", (owner,)).fetchall()
    return {"spaces": [_space_public(row) for row in rows], "moved": moved, "deleted": deleted}


def migrate_progress_records() -> dict[str, int]:
    """为存量进度记录补齐稳定的 id 与 updated_at（保持原有顺序与 created_at），幂等可重复执行。"""
    now = time.time()
    id_filled = 0
    updated_at_filled = 0
    todos_touched = 0
    with transaction() as conn:
        rows = conn.execute("SELECT id, progress, created_at FROM todos").fetchall()
        for row in rows:
            try:
                entries = json.loads(row["progress"] or "[]")
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(entries, list) or not entries:
                continue
            changed = False
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if not entry.get("id"):
                    entry["id"] = secrets.token_hex(8)
                    id_filled += 1
                    changed = True
                if "created_at" not in entry or entry["created_at"] is None:
                    entry["created_at"] = row["created_at"] or now
                    changed = True
                if "updated_at" not in entry or entry["updated_at"] is None:
                    entry["updated_at"] = entry["created_at"]
                    updated_at_filled += 1
                    changed = True
            if changed:
                conn.execute(
                    "UPDATE todos SET progress = ? WHERE id = ?",
                    (json.dumps(entries, ensure_ascii=False), row["id"]),
                )
                todos_touched += 1
    return {
        "todos_touched": todos_touched,
        "progress_id_filled": id_filled,
        "progress_updated_at_filled": updated_at_filled,
    }


def purge_user(owner: str) -> None:
    """删除账号时清理其全部待办与分区。"""
    with connect() as conn:
        conn.execute("DELETE FROM todos WHERE owner = ?", (owner,))
        conn.execute("DELETE FROM todo_spaces WHERE owner = ?", (owner,))
