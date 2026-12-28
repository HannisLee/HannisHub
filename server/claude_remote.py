"""在 GPU 服务器上执行的 Claude Code 会话采集与启动脚本。

由 Hub 通过 SSH 标准输入下发给远端 python3，不在服务器上安装文件，只依赖标准库。
Hub 会在脚本前拼接一行 `REQ = {...}` 作为请求参数，脚本向标准输出写一个 JSON。
采集是只读的；只有 start / stop 会启动或停止由 Hub 发起的 Claude 进程。
"""

import glob
import hashlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import uuid as uuidlib

CLAUDE_DIR = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
RUN_DIR = os.path.expanduser("~/.cache/hannishub-claude")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
READ_LIMIT = 32 * 1024 * 1024  # 单次同步读取的原始字节上限，剩余部分由下一轮继续
TEXT_LIMIT = 40_000
TOOL_LIMIT = 8_000


def clip(text, limit):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + f"\n…（已截断，原文 {len(text)} 字符）"


def blocks_text(content):
    """把消息内容拼成文本，图片等非文本块用占位符表示。"""
    if isinstance(content, str):
        return content
    parts = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            parts.append(block.get("text") or "")
        elif block.get("type") == "image":
            parts.append("[图片]")
        elif block.get("type") == "document":
            parts.append("[文档]")
    return "\n".join(parts)


def clean_user(text):
    """去掉客户端注入的标签，还原用户实际输入。"""
    text = re.sub(r"<system-reminder>.*?</system-reminder>", "", text, flags=re.S)
    if "<local-command-caveat>" in text or "<local-command-stdout>" in text:
        return ""
    command = re.search(r"<command-name>(.*?)</command-name>", text, re.S)
    if command:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return (command[1].strip() + " " + (args[1].strip() if args else "")).strip()
    return re.sub(r"</?pasted_content[^>]*>", "", text).strip()


def convert(d):
    """一条原始记录转换为零到多个展示事件。"""
    kind = d.get("type")
    base = {"t": d.get("timestamp")}
    if d.get("isSidechain"):
        return []
    if kind == "user":
        content = (d.get("message") or {}).get("content")
        events = []
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                events.append({**base, "k": "result", "id": block.get("tool_use_id"),
                               "x": clip(blocks_text(block.get("content")), TOOL_LIMIT),
                               **({"err": 1} if block.get("is_error") else {})})
        if d.get("isCompactSummary"):
            return [{**base, "k": "notice", "x": "上下文已压缩", "more": clip(blocks_text(content), TEXT_LIMIT)}]
        if d.get("isMeta") or d.get("isVisibleInTranscriptOnly"):
            return events
        raw = blocks_text(content)
        origin = (d.get("origin") or {}).get("kind")
        if raw.lstrip().startswith("<task-notification>") or origin == "task-notification":
            summary = re.search(r"<summary>(.*?)</summary>", raw, re.S)
            return events + [{**base, "k": "notice", "x": clip(summary[1].strip() if summary else "后台任务通知", 500)}]
        text = clean_user(raw)
        if text:
            events.append({**base, "k": "user", "x": clip(text, TEXT_LIMIT)})
        return events
    if kind == "assistant":
        message = d.get("message") or {}
        if d.get("isApiErrorMessage"):
            return [{**base, "k": "notice", "err": 1, "x": clip(blocks_text(message.get("content")), 2000)}]
        events = []
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and (block.get("text") or "").strip():
                events.append({**base, "k": "text", "x": clip(block["text"], TEXT_LIMIT)})
            elif block.get("type") == "thinking" and (block.get("thinking") or "").strip():
                events.append({**base, "k": "think", "x": clip(block["thinking"], TEXT_LIMIT)})
            elif block.get("type") == "tool_use":
                value = block.get("input") or {}
                value = {k: clip(v, TOOL_LIMIT) if isinstance(v, (str, list, dict)) else v for k, v in value.items()}
                events.append({**base, "k": "tool", "id": block.get("id"), "name": block.get("name"), "input": value})
        return events
    if kind == "attachment":
        item = d.get("attachment") or {}
        if item.get("type") == "queued_command" and item.get("commandMode") == "prompt":
            text = clean_user(blocks_text(item.get("prompt")))
            if text:
                return [{**base, "k": "user", "x": clip(text, TEXT_LIMIT)}]
    return []


def collect_meta(d, meta, sid):
    kind = d.get("type")
    if kind == "custom-title":
        meta["custom_title"] = d.get("customTitle") or ""
    elif kind == "ai-title":
        meta["ai_title"] = d.get("aiTitle") or ""
    elif kind == "derived-from":
        # 祖先链由旧到新，最近一次 fork / branch 或“由某会话启动”就是直接父级；
        # 祖先文件可能已被清理，因此把候选全部交给 Hub 选择。
        parents = []
        for item in reversed(d.get("sessions") or []):
            if not isinstance(item, dict):
                continue
            pid, via = item.get("id"), item.get("via")
            if pid and pid != sid and (via in ("fork", "branch") or (via == "launch" and item.get("started") == sid)):
                if [pid, via] not in parents:
                    parents.append([pid, via])
        if d.get("sessionId") not in (None, sid):
            # 记录是从上一级原样复制来的，复制来源才是最近的父级
            parents.insert(0, [d["sessionId"], "fork"])
        meta["parents"] = parents
    if isinstance(d.get("forkedFrom"), dict) and not meta.get("parents"):
        meta["parents"] = [[d["forkedFrom"].get("sessionId"), "fork"]]
    if d.get("uuid") and not d.get("isSidechain"):
        if d.get("cwd"):
            meta.setdefault("cwd", d["cwd"])
        meta.setdefault("root", d["uuid"])
        if d.get("timestamp"):
            meta.setdefault("created", d["timestamp"])
            if kind in ("user", "assistant"):
                meta["updated"] = d["timestamp"]
        model = (d.get("message") or {}).get("model") if kind == "assistant" else None
        if model and not model.startswith("<"):
            meta["model"] = model


def anchor_at(handle, offset):
    """已读位置前 64 字节的指纹，用来识别文件被整体改写。"""
    start = max(0, offset - 64)
    handle.seek(start)
    return hashlib.sha1(handle.read(offset - start)).hexdigest()


def scan_files(known):
    budget = READ_LIMIT
    files, ids, more = [], [], False
    paths = glob.glob(os.path.join(CLAUDE_DIR, "projects", "*", "*.jsonl"))
    stats = []
    for path in paths:
        sid = os.path.basename(path)[:-6]
        if UUID.fullmatch(sid):
            try:
                stats.append((os.stat(path), path, sid))
            except OSError:
                continue
    # 同一会话被复制到多个项目目录时取最近更新的一份；同时让最近的会话最先可见
    stats.sort(key=lambda row: row[0].st_mtime, reverse=True)
    seen = set()
    for stat, path, sid in stats:
        if sid in seen:
            continue
        seen.add(sid)
        ids.append(sid)
        offset, anchor = known.get(sid) or (0, "")
        if stat.st_size == offset:
            continue
        if budget <= 0:
            more = True
            continue
        try:
            with open(path, "rb") as handle:
                reset = offset > stat.st_size or bool(offset and anchor_at(handle, offset) != anchor)
                if reset:
                    offset = 0
                handle.seek(offset)
                data = handle.read(budget)
                end = data.rfind(b"\n") + 1
                if not end and len(data) == budget and offset + len(data) < stat.st_size:
                    data += handle.readline()  # 单行超过预算时整行读完，避免永远无法前进
                    end = data.rfind(b"\n") + 1
                if not end:
                    continue
                if offset + len(data) < stat.st_size:
                    more = True
                budget -= len(data)
                events, meta = [], {}
                for line in data[:end].split(b"\n"):
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    collect_meta(record, meta, sid)
                    events.extend(convert(record))
                files.append({"id": sid, "offset": offset + end, "anchor": anchor_at(handle, offset + end),
                              "reset": reset, "events": events, "meta": meta})
        except OSError:
            continue
    return {"files": files, "ids": ids, "more": more}


def proc_start(pid):
    try:
        with open(f"/proc/{int(pid)}/stat") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else fields[19]
    except (OSError, ValueError, TypeError, IndexError):
        return None


def machine_id():
    try:
        with open("/etc/machine-id") as handle:
            return handle.read().strip()
    except OSError:
        return ""


def read_json(path):
    try:
        with open(path) as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def scan_live():
    """读取 Claude 客户端的进程登记。/home 为多机共享，只核验属于本机的进程。"""
    mine, live = machine_id(), []
    for path in glob.glob(os.path.join(CLAUDE_DIR, "sessions", "*.json")):
        d = read_json(path)
        if not d or not mine or mine not in str(d.get("pidDomain") or ""):
            continue
        live.append({"id": d.get("sessionId"), "status": d.get("status"), "updated": (d.get("updatedAt") or 0) / 1000,
                     "alive": proc_start(d.get("pid")) == str(d.get("procStart"))})
    return live


def scan_runs():
    """由 Hub 启动的运行；结束后从输出中读取是否报错。"""
    host, runs = socket.gethostname(), []
    for path in glob.glob(os.path.join(RUN_DIR, "*.json")):
        d = read_json(path)
        if not d or d.get("host") != host:
            continue
        run = {"id": d["id"], "started": d["started"], "alive": proc_start(d["pid"]) == d["proc_start"]}
        if not run["alive"]:
            run["error"] = run_error(path[:-5] + ".log", bool(d.get("stopped")))
        runs.append(run)
    return runs


def run_error(log, stopped):
    if stopped:
        return "已手动停止"
    try:
        with open(log, "rb") as handle:
            handle.seek(max(0, os.path.getsize(log) - 200_000))
            text = handle.read().decode("utf-8", "replace").strip()
    except OSError:
        return "找不到运行日志"
    try:
        result = json.loads(text.splitlines()[-1])
        if not result.get("is_error"):
            return ""
        return clip(result.get("result") or result.get("subtype") or "运行出错", 1000)
    except (ValueError, IndexError, AttributeError):
        return clip(text[-1000:] or "Claude 异常退出，没有输出", 1000)


def start(req):
    cwd = os.path.expanduser(req["cwd"])
    if not os.path.isdir(cwd):
        return {"error": f"目录不存在：{cwd}"}
    sid = req["id"]
    os.makedirs(RUN_DIR, mode=0o700, exist_ok=True)
    base = os.path.join(RUN_DIR, sid)
    current = read_json(base + ".json")
    if current and current.get("host") == socket.gethostname() and proc_start(current["pid"]) == current["proc_start"]:
        return {"error": "该对话正在执行"}
    args = ["claude", "-p", "--output-format", "json", "--permission-prompts", "none"]
    if req.get("fork_from"):
        args += ["--resume", req["fork_from"], "--fork-session", "--session-id", sid]
    elif req.get("resume"):
        args += ["--resume", sid]
    else:
        args += ["--session-id", sid]
    if req.get("mode"):
        args += ["--permission-mode", req["mode"]]
    if req.get("model"):
        args += ["--model", req["model"]]
    prompt_path = base + ".prompt"
    fd = os.open(prompt_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(req["prompt"])
    log_fd = os.open(base + ".log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(prompt_path) as stdin:
        # 登录 shell 提供与手动使用时一致的 PATH；参数不经 shell 解析
        proc = subprocess.Popen(
            ["bash", "-lc", 'export PATH="$HOME/.local/bin:$PATH"; exec "$@"', "claude"] + args,
            cwd=cwd, stdin=stdin, stdout=log_fd, stderr=log_fd, start_new_session=True)
    os.close(log_fd)
    os.unlink(prompt_path)
    record = {"id": sid, "host": socket.gethostname(), "pid": proc.pid, "proc_start": proc_start(proc.pid),
              "started": time.time()}
    write_json(base + ".json", record)
    time.sleep(1.5)
    if proc.poll() is not None:
        error = run_error(base + ".log", False)
        if error:
            return {"error": f"Claude 启动失败：{error}"}
    return {"ok": True, "id": sid}


def write_json(path, value):
    temp = f"{path}.{uuidlib.uuid4().hex}.tmp"
    with open(temp, "w") as handle:
        json.dump(value, handle)
    os.replace(temp, path)


def stop(req):
    """只停止 Hub 启动的进程；核对启动时间，避免误杀复用了进程号的其他程序。"""
    path = os.path.join(RUN_DIR, req["id"] + ".json")
    d = read_json(path)
    if not d or d.get("host") != socket.gethostname() or proc_start(d["pid"]) != d["proc_start"]:
        return {"error": "没有找到由本页面启动的运行"}
    write_json(path, {**d, "stopped": True})
    os.killpg(d["pid"], signal.SIGTERM)
    for _ in range(50):
        if proc_start(d["pid"]) != d["proc_start"]:
            break
        time.sleep(0.1)
    else:
        os.killpg(d["pid"], signal.SIGKILL)
    return {"ok": True}


def main(req):
    if req["action"] == "start":
        return start(req)
    if req["action"] == "stop":
        return stop(req)
    result = {"host": socket.gethostname(), "live": scan_live(), "runs": scan_runs()}
    if req.get("files"):
        result.update(scan_files(req.get("known") or {}))
    return result


if __name__ == "__main__":
    json.dump(main(globals()["REQ"]), sys.stdout, ensure_ascii=False, separators=(",", ":"))
