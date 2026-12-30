"""Hub 只经本机私有套接字控制修复服务，不持有 CLI 子进程。"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import HTTPException

from server import jasna_manager

UNIT = "hannishub-jasna.service"
# 修复后台需要加载新代码时递增。调度器发现版本不一致，会在没有修复运行时重启后台。
SERVICE_VERSION = 2


def socket_path() -> Path:
    override = os.environ.get("HANNISHUB_JASNA_SOCKET")
    if override:
        return Path(override).expanduser()
    if os.environ.get("HANNISHUB_DB_PATH"):
        # 临时 Hub 未配置独立服务时，不可连接线上套接字。
        from core.database import db_path
        return db_path().with_suffix(".jasna.sock")
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(runtime) / "hannishub-jasna" / "tasks.sock"


def _start_service(path: Path) -> None:
    if not os.environ.get("HANNISHUB_JASNA_SOCKET") and not os.environ.get("HANNISHUB_DB_PATH"):
        subprocess.run(["systemctl", "--user", "start", UNIT], check=True, timeout=10)
    # Type=exec 仅保证进程已执行，等待 Python 导入与套接字绑定完成。
    deadline = time.monotonic() + 8
    while not path.is_socket():
        if time.monotonic() >= deadline:
            raise TimeoutError("等待 Jasna 服务超时")
        time.sleep(0.05)


def restart_service() -> bool:
    """仅供调度器在没有修复运行时调用。隔离环境不接触线上服务。"""
    if os.environ.get("HANNISHUB_JASNA_SOCKET") or os.environ.get("HANNISHUB_DB_PATH"):
        return False
    subprocess.run(["systemctl", "--user", "restart", UNIT], check=True, timeout=100)
    return True


def task_request(action: str, owner: str, task_id: str = "", **payload: Any) -> dict[str, Any]:
    """只在启动修复时拉起服务。首次修复前仍能查询、清理历史结果。"""
    path = socket_path()
    try:
        if not path.is_socket():
            if action == "start":
                _start_service(path)
            elif action == "list":
                return {"tasks": jasna_manager.list_tasks(owner), "version": SERVICE_VERSION}
            elif action == "get":
                return jasna_manager.get_task(task_id, owner)
            elif action == "delete":
                jasna_manager.delete_task(task_id, owner)
                return {"ok": True}
            else:
                raise KeyError("任务不存在")

        # 只重试连接，避免请求已送达时重复启动同一任务。
        transport = httpx.HTTPTransport(uds=str(path), retries=2)
        with httpx.Client(transport=transport, timeout=20, trust_env=False) as client:
            response = client.post("http://localhost/task", json={
                "action": action, "owner": owner, "task_id": task_id, **payload,
            })
        if response.status_code in (400, 404):
            raise HTTPException(response.status_code, response.json()["detail"])
        response.raise_for_status()
        return response.json()
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (httpx.HTTPError, subprocess.SubprocessError, OSError) as exc:
        logging.exception("Jasna 独立服务不可用")
        raise HTTPException(503, f"无法连接 Jasna 后台，请检查 {UNIT}") from exc
