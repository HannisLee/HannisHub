"""Jasna 持久队列。独立调度器仅通过私有套接字派发，不接管或终止已运行的 CLI。"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

from core import auth, database
from server import file_manager, jasna_client, jasna_manager


class Batch(BaseModel):
    profile_name: str = ""
    configs: list[dict[str, Any]] = Field(min_length=1)


class Move(BaseModel):
    before: int | None = None  # 移到该等待项之前，为空时移到末尾


# 正在启动的项始终在最前，其次是失败项，等待项按手动顺序排列。
_ORDER = "ORDER BY submitted IS NULL, error IS NULL, COALESCE(position,id), id"


def _ensure_dispatcher() -> None:
    if os.environ.get("HANNISHUB_JASNA_SOCKET") or os.environ.get("HANNISHUB_DB_PATH"):
        return
    try:
        subprocess.run(["systemctl", "--user", "start", "hannishub-jasna-queue.service"],
                       check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "无法启动 Jasna 队列服务") from exc


def has_pending(owner: str) -> bool:
    with database.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM jasna_queue WHERE owner=? AND error IS NULL LIMIT 1",
                                 (owner,)).fetchone())


def snapshot(owner: str) -> dict:
    with database.connect() as conn:
        rows = conn.execute(f"SELECT id,input,profile,submitted,error FROM jasna_queue WHERE owner=? {_ORDER}",
                            (owner,)).fetchall()
    data = jasna_client.task_request("list", owner)
    root = file_manager.JASNA_UPLOAD_ROOT.expanduser()
    try:
        while not root.exists() and root != root.parent:
            root = root.parent
        data["disk_free_bytes"] = shutil.disk_usage(root).free
    except OSError:
        data["disk_free_bytes"] = None
    # 启动请求与列表刷新可能交错，同一文件只显示一次。
    data["queue"] = [dict(row) for row in rows if not any(
        t["input"] == row["input"] and (t["status"] == "running" or
        (row["submitted"] is not None and t["created_at"] >= row["submitted"])) for t in data["tasks"]
    )]
    return data


def enqueue(owner: str, batch: Batch) -> dict:
    configs = []
    for raw in batch.configs:
        config = jasna_manager.normalize_config(raw)
        try:
            jasna_manager.build_cli_args(config, require_input=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, str(exc)) from exc
        source = Path(str(config["input"]).strip()).expanduser()
        if not source.is_absolute() or not (source.is_file() or source.is_dir()):
            raise HTTPException(400, "请选择服务器上已存在的文件或目录")
        config["input"] = str(source)
        configs.append(config)
    for config in configs[:-1]:
        config.update(post_export_action="none", post_export_command="")
    # 不持有 SQLite 写锁等待修复进程，后者完成任务时也需要写入同一数据库。
    state = snapshot(owner)
    seen = {row["input"] for row in state["queue"]}
    seen.update(t["input"] for t in state["tasks"] if t["status"] == "running")
    _ensure_dispatcher()
    with database.transaction() as conn:
        seen.update(row["input"] for row in conn.execute("SELECT input FROM jasna_queue WHERE owner=?", (owner,)))
        for config in configs:
            if config["input"] in seen:
                raise HTTPException(409, "所选文件已在队列中，请刷新后重试")
            seen.add(config["input"])
            conn.execute("INSERT INTO jasna_queue(owner,input,profile,config) VALUES(?,?,?,?)",
                         (owner, config["input"], batch.profile_name, json.dumps(config, ensure_ascii=False)))
    return {"added": len(configs)}


def remove(owner: str, item_id: int) -> dict:
    with database.transaction() as conn:
        removed = conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=? AND submitted IS NULL",
                               (owner, item_id))
        if not removed.rowcount:
            raise HTTPException(409, "任务已开始或已移出队列")
    return {"ok": True}


def move(owner: str, item_id: int, target: Move) -> dict:
    """调整等待项顺序；只在现有排序值之间重新分配，新入队项的编号仍然最大。"""
    with database.transaction() as conn:
        rows = conn.execute(f"SELECT id,config,COALESCE(position,id) AS rank FROM jasna_queue "
                            f"WHERE owner=? AND submitted IS NULL AND error IS NULL {_ORDER}", (owner,)).fetchall()
        old = [row["id"] for row in rows]
        if item_id not in old or (target.before is not None and target.before not in old):
            raise HTTPException(409, "队列已变化，请重新拖动")
        if target.before == item_id:
            return {"ok": True}
        order = [i for i in old if i != item_id]
        order.insert(len(order) if target.before is None else order.index(target.before), item_id)
        for rank, moved in zip([row["rank"] for row in rows], order):
            conn.execute("UPDATE jasna_queue SET position=? WHERE owner=? AND id=?", (rank, owner, moved))
        if order[-1] != old[-1]:
            # 队列结束动作跟随队尾，不能因拖动而丢失或误触发关机。
            configs = {row["id"]: json.loads(row["config"]) for row in rows}
            previous, last = configs[old[-1]], configs[order[-1]]
            last.update(post_export_action=previous.get("post_export_action", "none"),
                        post_export_command=previous.get("post_export_command", ""))
            previous.update(post_export_action="none", post_export_command="")
            for changed in (old[-1], order[-1]):
                conn.execute("UPDATE jasna_queue SET config=? WHERE owner=? AND id=?",
                             (json.dumps(configs[changed], ensure_ascii=False), owner, changed))
    return {"ok": True}


def dispatch_one(owner: str) -> None:
    """只领取队首；进程重启后按路径及提交时间核对可能已经送达的请求。"""
    with database.connect() as conn:
        item = conn.execute(f"SELECT * FROM jasna_queue WHERE owner=? AND error IS NULL {_ORDER} LIMIT 1",
                            (owner,)).fetchone()
    if not item:
        return
    key = (owner, item["id"])
    tasks = jasna_client.task_request("list", owner)["tasks"]
    if item["submitted"] is not None and any(t["input"] == item["input"] and
                                             t["created_at"] >= item["submitted"] for t in tasks):
        with database.transaction() as conn:
            conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=?", key)
        return
    if any(t["status"] == "running" for t in tasks):
        return
    if item["submitted"] is not None and time.time() - item["submitted"] < 30:
        return
    with database.transaction() as conn:
        claimed = conn.execute("UPDATE jasna_queue SET submitted=? WHERE owner=? AND id=? AND submitted IS ?",
                               (time.time(), *key, item["submitted"]))
        if not claimed.rowcount:
            return
        # 拖动可能在读取队首后改写了结束动作，领取后重新读取参数。
        config = json.loads(conn.execute("SELECT config FROM jasna_queue WHERE owner=? AND id=?", key)
                            .fetchone()["config"])
        if conn.execute("SELECT 1 FROM jasna_queue WHERE owner=? AND id<>? AND error IS NULL", key).fetchone():
            config.update(post_export_action="none", post_export_command="")
    try:
        source = Path(item["input"])
        if not (source.is_file() or source.is_dir()):
            raise HTTPException(400, "源文件已不存在")
        jasna_client.task_request("start", owner, config=config, profile_name=item["profile"])
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise
        # 停止信号已发出但旧 CLI 尚未退出时稍后再试。
        error = None if "已有 Jasna 修复任务运行中" in str(exc.detail) else str(exc.detail)
        with database.transaction() as conn:
            conn.execute("UPDATE jasna_queue SET submitted=NULL,error=? WHERE owner=? AND id=?", (error, *key))
        return
    with database.transaction() as conn:
        conn.execute("DELETE FROM jasna_queue WHERE owner=? AND id=?", key)


if __name__ == "__main__":
    while True:
        try:
            # Jasna 仅开放给唯一管理员；隔离实例由临时 Hub 控制访问。
            dispatch_one(auth.ADMIN_USERNAME)
        except Exception:
            logging.exception("Jasna 队列派发失败，将重新核对后台状态")
        time.sleep(2)
