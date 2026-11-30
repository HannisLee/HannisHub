"""提示词大厅：按账号保存收集的提示词与自定义 Label 标签。"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any

from fastapi import HTTPException

from core.database import connect, transaction

MAX_LABELS = 80
MAX_LABEL_NAME_CHARS = 24
MAX_ITEMS = 2_000
MAX_TITLE_CHARS = 80
MAX_CONTENT_CHARS = 200_000
MAX_NOTE_CHARS = 500
MAX_ITEM_LABELS = 10

# 精选深色主题标签色板，与站内暖黑风格协调
LABEL_COLORS = ("terracotta", "amber", "sage", "sky", "violet", "rose", "slate")


def _clean_label_name(value: Any) -> str:
    """清理 Label 名称，压缩空白并限制长度。"""
    name = " ".join(str(value or "").split())
    if not name:
        raise HTTPException(status_code=400, detail="Label 名称不能为空")
    if len(name) > MAX_LABEL_NAME_CHARS:
        raise HTTPException(status_code=400, detail=f"Label 名称最多 {MAX_LABEL_NAME_CHARS} 个字符")
    return name


def _clean_label_color(value: Any, *, fallback_index: int = 0) -> str:
    """校验标签颜色键，未指定时按序号分配默认色。"""
    color = str(value or "").strip().lower()
    if not color:
        return LABEL_COLORS[fallback_index % len(LABEL_COLORS)]
    if color not in LABEL_COLORS:
        raise HTTPException(status_code=400, detail="不支持的 Label 颜色")
    return color


def _clean_title(value: Any) -> str:
    """清理提示词标题，允许留空。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="标题必须是字符串")
    title = " ".join(value.split())
    if len(title) > MAX_TITLE_CHARS:
        raise HTTPException(status_code=400, detail=f"标题最多 {MAX_TITLE_CHARS} 个字符")
    return title


def _clean_content(value: Any) -> str:
    """校验提示词正文，保留用户原始换行与缩进。"""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="提示词内容不能为空")
    content = value.replace("\r\n", "\n").replace("\r", "\n")
    if not content.strip():
        raise HTTPException(status_code=400, detail="提示词内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise HTTPException(status_code=400, detail=f"提示词最多 {MAX_CONTENT_CHARS} 个字符")
    return content


def _clean_note(value: Any) -> str:
    """清理备注说明，允许留空。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="备注必须是字符串")
    note = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(note) > MAX_NOTE_CHARS:
        raise HTTPException(status_code=400, detail=f"备注最多 {MAX_NOTE_CHARS} 个字符")
    return note


def _clean_item_labels(conn: sqlite3.Connection, owner: str, value: Any) -> list[str]:
    """校验并去重提示词关联的 Label ID 列表，仅保留当前账号已存在的 Label。"""
    if value is None:
        return []
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="labels 必须是数组")
    raw_ids: list[str] = []
    seen: set[str] = set()
    for item in value:
        label_id = str(item or "").strip()
        if not label_id or label_id in seen:
            continue
        seen.add(label_id)
        raw_ids.append(label_id)
    if len(raw_ids) > MAX_ITEM_LABELS:
        raise HTTPException(status_code=400, detail=f"单条提示词最多关联 {MAX_ITEM_LABELS} 个 Label")
    if not raw_ids:
        return []
    rows = conn.execute(
        "SELECT id FROM prompt_lobby_labels WHERE owner = ?",
        (owner,),
    ).fetchall()
    valid_ids = {str(row["id"]) for row in rows}
    missing = [label_id for label_id in raw_ids if label_id not in valid_ids]
    if missing:
        raise HTTPException(status_code=400, detail="包含不存在的 Label")
    return raw_ids


def _public_label(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "color": row["color"] or LABEL_COLORS[0],
        "sort": row["sort"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _parse_labels_json(raw: Any) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item]


def _public_item(row: sqlite3.Row, valid_label_ids: set[str] | None = None) -> dict[str, Any]:
    labels = _parse_labels_json(row["labels"])
    if valid_label_ids is not None:
        labels = [label_id for label_id in labels if label_id in valid_label_ids]
    return {
        "id": row["id"],
        "title": row["title"],
        "content": row["content"],
        "note": row["note"],
        "labels": labels,
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_lobby(owner: str) -> dict[str, Any]:
    """读取当前账号的全部 Label 与收集的提示词。"""
    with connect() as conn:
        label_rows = conn.execute(
            "SELECT * FROM prompt_lobby_labels WHERE owner = ? ORDER BY sort, created_at, rowid",
            (owner,),
        ).fetchall()
        item_rows = conn.execute(
            "SELECT * FROM prompt_lobby_items WHERE owner = ? ORDER BY pinned DESC, updated_at DESC, rowid DESC",
            (owner,),
        ).fetchall()
    labels = [_public_label(row) for row in label_rows]
    valid_ids = {label["id"] for label in labels}
    items = [_public_item(row, valid_ids) for row in item_rows]
    return {
        "labels": labels,
        "items": items,
        "colors": list(LABEL_COLORS),
    }


def create_label(owner: str, payload: dict[str, Any]) -> dict[str, Any]:
    """新建自定义 Label。"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    name = _clean_label_name(payload.get("name"))
    now = time.time()
    label_id = f"pl_{secrets.token_hex(6)}"
    with transaction() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM prompt_lobby_labels WHERE owner = ?",
            (owner,),
        ).fetchone()[0]
        if count >= MAX_LABELS:
            raise HTTPException(status_code=409, detail=f"最多创建 {MAX_LABELS} 个 Label")
        color = _clean_label_color(payload.get("color"), fallback_index=int(count))
        try:
            conn.execute(
                "INSERT INTO prompt_lobby_labels(id, owner, name, color, sort, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (label_id, owner, name, color, float(count), now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="已存在同名 Label") from exc
        row = conn.execute("SELECT * FROM prompt_lobby_labels WHERE id = ?", (label_id,)).fetchone()
    return _public_label(row)


def update_label(owner: str, label_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """修改 Label 名称或颜色。"""
    if not isinstance(payload, dict) or not {"name", "color"} & payload.keys():
        raise HTTPException(status_code=400, detail="没有可修改的字段")
    changes: dict[str, Any] = {}
    if "name" in payload:
        changes["name"] = _clean_label_name(payload["name"])
    if "color" in payload:
        changes["color"] = _clean_label_color(payload["color"])
    changes["updated_at"] = time.time()
    assignments = ", ".join(f"{key} = ?" for key in changes)
    with transaction() as conn:
        try:
            cursor = conn.execute(
                f"UPDATE prompt_lobby_labels SET {assignments} WHERE id = ? AND owner = ?",
                (*changes.values(), label_id, owner),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="已存在同名 Label") from exc
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Label 不存在")
        row = conn.execute("SELECT * FROM prompt_lobby_labels WHERE id = ?", (label_id,)).fetchone()
    return _public_label(row)


def delete_label(owner: str, label_id: str) -> None:
    """删除 Label，并从已关联提示词中移除该 Label ID。"""
    with transaction() as conn:
        cursor = conn.execute(
            "DELETE FROM prompt_lobby_labels WHERE id = ? AND owner = ?",
            (label_id, owner),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Label 不存在")
        rows = conn.execute(
            "SELECT id, labels FROM prompt_lobby_items WHERE owner = ? AND labels LIKE ?",
            (owner, f"%{label_id}%"),
        ).fetchall()
        for row in rows:
            current = _parse_labels_json(row["labels"])
            updated = [item for item in current if item != label_id]
            if updated != current:
                conn.execute(
                    "UPDATE prompt_lobby_items SET labels = ? WHERE id = ? AND owner = ?",
                    (json.dumps(updated, ensure_ascii=False), row["id"], owner),
                )


def create_item(owner: str, payload: dict[str, Any]) -> dict[str, Any]:
    """新增一条收集的提示词。"""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    title = _clean_title(payload.get("title"))
    content = _clean_content(payload.get("content"))
    note = _clean_note(payload.get("note"))
    pinned = 1 if bool(payload.get("pinned")) else 0
    now = time.time()
    item_id = f"pli_{secrets.token_hex(8)}"
    with transaction() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM prompt_lobby_items WHERE owner = ?",
            (owner,),
        ).fetchone()[0]
        if count >= MAX_ITEMS:
            raise HTTPException(status_code=409, detail=f"最多收藏 {MAX_ITEMS} 条提示词")
        labels = _clean_item_labels(conn, owner, payload.get("labels"))
        conn.execute(
            "INSERT INTO prompt_lobby_items(id, owner, title, content, note, labels, pinned, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item_id, owner, title, content, note, json.dumps(labels, ensure_ascii=False), pinned, now, now),
        )
        row = conn.execute("SELECT * FROM prompt_lobby_items WHERE id = ?", (item_id,)).fetchone()
    return _public_item(row)


def update_item(owner: str, item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """修改收集的提示词（标题、正文、备注、Label 或置顶状态）。"""
    allowed = {"title", "content", "note", "labels", "pinned"}
    if not isinstance(payload, dict) or not (allowed & payload.keys()):
        raise HTTPException(status_code=400, detail="没有可修改的字段")
    changes: dict[str, Any] = {}
    if "title" in payload:
        changes["title"] = _clean_title(payload["title"])
    if "content" in payload:
        changes["content"] = _clean_content(payload["content"])
    if "note" in payload:
        changes["note"] = _clean_note(payload["note"])
    if "pinned" in payload:
        if type(payload["pinned"]) is not bool:
            raise HTTPException(status_code=400, detail="pinned 必须是布尔值")
        changes["pinned"] = 1 if payload["pinned"] else 0
    with transaction() as conn:
        if "labels" in payload:
            labels = _clean_item_labels(conn, owner, payload["labels"])
            changes["labels"] = json.dumps(labels, ensure_ascii=False)
        # 仅切换置顶时保留原更新时间，避免打乱常规排序
        if set(payload.keys()) != {"pinned"}:
            changes["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in changes)
        cursor = conn.execute(
            f"UPDATE prompt_lobby_items SET {assignments} WHERE id = ? AND owner = ?",
            (*changes.values(), item_id, owner),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="提示词不存在")
        row = conn.execute("SELECT * FROM prompt_lobby_items WHERE id = ?", (item_id,)).fetchone()
    return _public_item(row)


def delete_item(owner: str, item_id: str) -> None:
    """删除收集的提示词。"""
    with transaction() as conn:
        cursor = conn.execute(
            "DELETE FROM prompt_lobby_items WHERE id = ? AND owner = ?",
            (item_id, owner),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="提示词不存在")


def purge_user(owner: str) -> None:
    """删除账号时清理其提示词大厅数据。"""
    with transaction() as conn:
        conn.execute("DELETE FROM prompt_lobby_items WHERE owner = ?", (owner,))
        conn.execute("DELETE FROM prompt_lobby_labels WHERE owner = ?", (owner,))
