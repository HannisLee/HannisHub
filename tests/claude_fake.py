"""为 Claude 对话测试准备假的 ssh、服务器家目录与 claude 命令，不连接真实服务器。"""

import json
import os
import sys
import time
import uuid
from pathlib import Path

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time, uuid
args = sys.argv[1:]
get = lambda name: args[args.index(name) + 1] if name in args else None
prompt = sys.stdin.read()
if "启动失败" in prompt:
    print("模拟的启动错误"); sys.exit(1)
resume, sid = get("--resume"), get("--session-id") or get("--resume")
folder = os.path.expanduser("~/.claude/projects/-fake"); os.makedirs(folder, exist_ok=True)
now = lambda: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
with open(f"{folder}/{sid}.jsonl", "a") as out:
    def emit(value): out.write(json.dumps(value, ensure_ascii=False) + "\n"); out.flush()
    if "--fork-session" in args:
        for line in open(f"{folder}/{resume}.jsonl"): out.write(line)
        emit({"type": "derived-from", "sessionId": sid, "sessions": [{"id": resume, "via": "fork"}]})
    base = lambda: {"uuid": str(uuid.uuid4()), "timestamp": now(), "cwd": os.getcwd()}
    emit({**base(), "type": "user", "message": {"content": prompt}})
    time.sleep(float(os.environ.get("FAKE_CLAUDE_SECONDS", "3")))
    emit({**base(), "type": "assistant", "message": {"model": "claude-test", "content": [{"type": "text", "text": "收到：" + prompt}]}})
print(json.dumps({"type": "result", "is_error": False, "result": "ok"}))
'''


def record(kind, content, when, parent_cwd="/home/demo/alpha", **extra):
    return {"type": kind, "uuid": str(uuid.uuid4()), "timestamp": when, "cwd": parent_cwd,
            "message": {"content": content, **({"model": "claude-test"} if kind == "assistant" else {})}, **extra}


def write_session(home: Path, sid: str, records: list, project="-home-demo-alpha", mode="w") -> Path:
    folder = home / ".claude/projects" / project
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sid}.jsonl"
    with path.open(mode) as handle:
        for item in records:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    return path


def write_live(home: Path, sid: str, status: str, pid: int, start: str) -> None:
    folder = home / ".claude/sessions"
    folder.mkdir(parents=True, exist_ok=True)
    machine = Path("/etc/machine-id").read_text().strip()
    (folder / f"{sid}.json").write_text(json.dumps({
        "sessionId": sid, "status": status, "pid": pid, "procStart": start,
        "pidDomain": f"linux:{machine}:pid:[1]", "updatedAt": time.time() * 1000}))


def prepare(root: Path) -> Path:
    """建立 bin/ssh 与两台服务器的家目录，返回应加入 PATH 的目录。"""
    for alias in ("ISLAB-38", "ISLAB-40"):
        target = root / alias / ".local/bin"
        target.mkdir(parents=True, exist_ok=True)
        (target / "claude").write_text(FAKE_CLAUDE)
        (target / "claude").chmod(0o755)
    ssh = root / "bin/ssh"
    ssh.parent.mkdir(exist_ok=True)
    ssh.write_text(f'''#!/bin/bash
alias="${{@: -2:1}}"
[ -e "{root}/$alias.down" ] && {{ echo "Connection refused" >&2; exit 255; }}
export HOME="{root}/$alias"
unset CLAUDE_CONFIG_DIR
exec {sys.executable} -
''')
    ssh.chmod(0o755)
    return ssh.parent


def seed(root: Path) -> dict:
    """端到端测试用的样例：两个项目、一个分叉、一个执行中和一个异常中断。"""
    home = root / "ISLAB-38"
    ids = {name: str(uuid.uuid4()) for name in ("root", "fork", "live", "dead", "long")}
    first = [record("user", "检查训练脚本", "2026-12-01T10:00:00.000Z"),
             record("assistant", [{"type": "text", "text": "## 结论\n\n- 正常\n  - 嵌套项\n\n| 项 | 值 |\n|---|---|\n| lr | `1e-4` |\n\n```python\nprint(1)\n```"},
                                  {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "nvidia-smi"}}], "2026-12-01T10:00:05.000Z"),
             record("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "GPU 空闲"}], "2026-12-01T10:00:06.000Z")]
    write_session(home, ids["root"], first + [{"type": "custom-title", "customTitle": "训练检查"}])
    write_session(home, ids["fork"], first + [
        {"type": "derived-from", "sessionId": ids["fork"], "sessions": [{"id": ids["root"], "via": "fork"}]},
        {"type": "custom-title", "customTitle": "分叉实验"},
        record("user", "换个学习率", "2026-12-01T11:00:00.000Z")])
    for name, title in (("live", "正在训练"), ("dead", "被打断的任务")):
        write_session(home, ids[name], [record("user", title, "2026-12-02T10:00:00.000Z", "/home/demo/beta"),
                      record("assistant", [{"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "python train.py"}}],
                             "2026-12-02T10:01:00.000Z", "/home/demo/beta")], "-home-demo-beta")
    write_session(home, ids["long"], [record("user", f"第 {i} 条消息", f"2026-11-01T10:{i // 60:02d}:{i % 60:02d}.000Z", "/home/demo/beta")
                                      for i in range(450)], "-home-demo-beta")
    start = Path(f"/proc/{os.getppid()}/stat").read_text().rsplit(")", 1)[1].split()[19]
    write_live(home, ids["live"], "busy", os.getppid(), start)
    write_live(home, ids["dead"], "busy", 999999999, "1")
    return ids


if __name__ == "__main__":
    base = Path(sys.argv[1])
    prepare(base)
    print(json.dumps(seed(base)))
