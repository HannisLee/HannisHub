"""远端 llama.cpp（ISLAB-32 / ISLAB-33）显卡巡检、按需选卡启动、停止与日志查看。"""

from __future__ import annotations

import asyncio
import logging
import shlex
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from core import llm_relay

logger = logging.getLogger(__name__)

IDLE_CHECK_INTERVAL_SECONDS = 60
_last_auto_stop: dict[str, Any] | None = None
_last_idle_check_mono: float = 0.0

MANAGED_HOSTS: list[dict[str, Any]] = [
    {"alias": "ISLAB-32", "ip": "10.10.2.32", "port": 8080},
    {"alias": "ISLAB-33", "ip": "10.10.2.33", "port": 8080},
]

LLAMA_SERVER_BIN = "/home/han.li/run/llama.cpp/build/bin/llama-server"
LLAMA_MODEL_PATH = "/home/han.li/run/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-Q5_K_M.gguf"
LLAMA_MMPROJ_PATH = "/home/han.li/run/Qwen4-35B-A3B-Uncensored-GGUF/mmproj-Qwen4-35B-A3B-BF16.gguf"
LLAMA_MODEL_ALIAS = "Qwen4-35B-A3B-Uncensored"
LLAMA_LOG_PATH = "/home/han.li/run/llama-server.log"

# Qwen4-35B-A3B Q5_K_M + mmproj + 409k context 实测约占用 ~39.5 GiB 显存
MIN_RECOMMENDED_FREE_MIB = 40000
SSH_CONNECT_TIMEOUT = 6
SSH_CMD_TIMEOUT = 15


def get_host_spec(alias: str) -> dict[str, Any] | None:
    cleaned = alias.strip()
    for item in MANAGED_HOSTS:
        if item["alias"] == cleaned or item["ip"] == cleaned:
            return item
    return None


def build_launch_command(gpu_index: int, port: int = 8080) -> str:
    """构造在远端服务器后台启动 llama-server 的 shell 命令。"""
    if gpu_index < 0 or gpu_index > 15:
        raise ValueError("显卡编号无效")
    args = [
        LLAMA_SERVER_BIN,
        "-m", LLAMA_MODEL_PATH,
        "--mmproj", LLAMA_MMPROJ_PATH,
        "--alias", LLAMA_MODEL_ALIAS,
        "--host", "0.0.0.0",
        "--port", str(port),
        "-ngl", "99",
        "-c", "819200",
        "-np", "2",
        "-kvu",
        "-fa", "on",
        "-ctk", "q8_0",
        "-ctv", "q8_0",
        "-b", "2048",
        "-ub", "1024",
        "--temp", "1.0",
        "--top-p", "0.95",
        "--top-k", "20",
        "--min-p", "0.0",
    ]
    quoted_cmd = " ".join(shlex.quote(a) for a in args)
    quoted_log = shlex.quote(LLAMA_LOG_PATH)
    return (
        f"nohup setsid env CUDA_VISIBLE_DEVICES={int(gpu_index)} {quoted_cmd} "
        f"> {quoted_log} 2>&1 < /dev/null & echo $!"
    )


async def _run_ssh(alias: str, remote_script: str, timeout: float = SSH_CMD_TIMEOUT) -> tuple[int, str, str]:
    """通过本机已配置公钥的 ssh 执行远端命令。"""
    proc = await asyncio.create_subprocess_exec(
        "ssh",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
        "-o", "StrictHostKeyChecking=accept-new",
        alias,
        remote_script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"SSH 连接或命令超时（>{int(timeout)}s）"
    return (
        proc.returncode if proc.returncode is not None else 1,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _parse_inspect_output(stdout: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """解析单次 SSH 巡检输出，返回 (gpus, processes)。"""
    section = ""
    gpu_rows: list[str] = []
    app_rows: list[str] = []
    proc_rows: list[str] = []

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if line in {"__GPUS__", "__APPS__", "__PROCS__"}:
            section = line
            continue
        if not line:
            continue
        if section == "__GPUS__":
            gpu_rows.append(line)
        elif section == "__APPS__":
            app_rows.append(line)
        elif section == "__PROCS__":
            proc_rows.append(line)

    uuid_to_index: dict[str, int] = {}
    gpus: list[dict[str, Any]] = []
    for row in gpu_rows:
        parts = [p.strip() for p in row.split(",")]
        if len(parts) < 6:
            continue
        try:
            idx = int(parts[0])
            uuid = parts[1]
            name = parts[2]
            mem_used = int(float(parts[3]))
            mem_total = int(float(parts[4]))
            util = int(float(parts[5]))
        except ValueError:
            continue
        uuid_to_index[uuid] = idx
        free_mib = max(0, mem_total - mem_used)
        gpus.append({
            "index": idx,
            "name": name,
            "memory_used_mib": mem_used,
            "memory_total_mib": mem_total,
            "memory_free_mib": free_mib,
            "utilization_pct": util,
            "enough_vram": free_mib >= MIN_RECOMMENDED_FREE_MIB,
        })

    pid_to_gpu: dict[int, int] = {}
    pid_to_mem: dict[int, int] = {}
    for row in app_rows:
        parts = [p.strip() for p in row.split(",")]
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            uuid = parts[1]
            used_mem = int(float(parts[2])) if parts[2] not in {"[N/A]", "N/A", ""} else 0
        except ValueError:
            continue
        if uuid in uuid_to_index:
            pid_to_gpu[pid] = uuid_to_index[uuid]
            pid_to_mem[pid] = used_mem

    processes: list[dict[str, Any]] = []
    for row in proc_rows:
        pieces = row.split(None, 1)
        if len(pieces) < 2:
            continue
        try:
            pid = int(pieces[0])
        except ValueError:
            continue
        cmd = pieces[1]
        if LLAMA_SERVER_BIN not in cmd:
            continue
        processes.append({
            "pid": pid,
            "gpu_index": pid_to_gpu.get(pid),
            "memory_used_mib": pid_to_mem.get(pid),
            "command": cmd,
        })

    return gpus, processes


async def _probe_llama_health(ip: str, port: int) -> str:
    """探测 llama-server /health 接口：ready / loading / starting。"""
    url = f"http://{ip}:{port}/health"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(2.0, connect=1.0)) as client:
            resp = await client.get(url)
        if resp.status_code == 200:
            return "ready"
        if resp.status_code == 503:
            return "loading"
        return f"http_{resp.status_code}"
    except httpx.HTTPError:
        return "starting"


async def _inspect_single_host(spec: dict[str, Any]) -> dict[str, Any]:
    alias = spec["alias"]
    ip = spec["ip"]
    port = int(spec["port"])

    script = (
        "echo __GPUS__; "
        "nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits 2>/dev/null || true; "
        "echo __APPS__; "
        "nvidia-smi --query-compute-apps=pid,gpu_uuid,used_memory --format=csv,noheader,nounits 2>/dev/null || true; "
        "echo __PROCS__; "
        f"pgrep -af {shlex.quote(f'^{LLAMA_SERVER_BIN}')} 2>/dev/null || true"
    )
    rc, stdout, stderr = await _run_ssh(alias, script)
    if rc != 0 and "__GPUS__" not in stdout:
        return {
            "alias": alias,
            "ip": ip,
            "port": port,
            "reachable": False,
            "error": (stderr.strip() or f"SSH 返回码 {rc}")[:240],
            "gpus": [],
            "processes": [],
            "running": False,
            "health": "stopped",
        }

    gpus, processes = _parse_inspect_output(stdout)
    running = len(processes) > 0
    health = await _probe_llama_health(ip, port) if running else "stopped"
    return {
        "alias": alias,
        "ip": ip,
        "port": port,
        "reachable": True,
        "error": None,
        "gpus": gpus,
        "processes": processes,
        "running": running,
        "health": health,
    }


def select_best_gpu(hosts: list[dict[str, Any]], host_alias: str | None = None) -> dict[str, Any] | None:
    """在指定主机或全部可用主机中选出空闲显存最大的显卡（相同显存时优先利用率更低者）。"""
    best: dict[str, Any] | None = None
    best_key: tuple[int, int] | None = None
    for host in hosts:
        if not host.get("reachable"):
            continue
        if host_alias and host["alias"] != host_alias:
            continue
        for gpu in host.get("gpus") or []:
            free_mib = int(gpu.get("memory_free_mib", 0))
            util = int(gpu.get("utilization_pct", 100))
            rank_key = (free_mib, -util)
            if best_key is None or rank_key > best_key:
                best_key = rank_key
                best = {
                    "host": host["alias"],
                    "ip": host["ip"],
                    "port": host["port"],
                    "gpu_index": gpu["index"],
                    "gpu_name": gpu["name"],
                    "memory_free_mib": free_mib,
                    "memory_total_mib": gpu["memory_total_mib"],
                    "utilization_pct": util,
                    "enough_vram": free_mib >= MIN_RECOMMENDED_FREE_MIB,
                }
    return best


async def inspect_cluster() -> dict[str, Any]:
    """并行巡检 ISLAB-32 与 ISLAB-33 的显卡与 llama-server 运行状态。"""
    hosts = list(await asyncio.gather(*(_inspect_single_host(spec) for spec in MANAGED_HOSTS)))
    active: dict[str, Any] | None = None
    for host in hosts:
        if host["running"] and host["processes"]:
            proc = host["processes"][0]
            active = {
                "host": host["alias"],
                "ip": host["ip"],
                "port": host["port"],
                "pid": proc["pid"],
                "gpu_index": proc.get("gpu_index"),
                "memory_used_mib": proc.get("memory_used_mib"),
                "health": host["health"],
                "upstream_base_url": f"http://{host['ip']}:{host['port']}",
            }
            break

    recommended = select_best_gpu(hosts)
    cfg = llm_relay.relay_service.load_config()
    return {
        "model_alias": LLAMA_MODEL_ALIAS,
        "min_recommended_free_mib": MIN_RECOMMENDED_FREE_MIB,
        "hosts": hosts,
        "active": active,
        "recommended": recommended,
        "idle_stop_minutes": int(cfg.get("idle_stop_minutes", llm_relay.DEFAULT_IDLE_STOP_MINUTES)),
        "idle_seconds": round(llm_relay.relay_service.idle_seconds()),
        "last_auto_stop": _last_auto_stop,
    }


async def start_remote_llama(
    *,
    host_alias: str | None = None,
    gpu_index: int | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """在指定或自动选出的服务器显卡上后台启动 llama-server，并同步更新中转站上游地址。"""
    cluster = await inspect_cluster()
    if cluster["active"]:
        act = cluster["active"]
        gpu_desc = f"GPU {act['gpu_index']}" if act["gpu_index"] is not None else "未知显卡"
        raise ValueError(f"模型已在 {act['host']}（{gpu_desc}，PID {act['pid']}）运行中，请先停止后再重新启动")

    chosen_host_alias = host_alias.strip() if host_alias else None
    if chosen_host_alias in {"", "auto"}:
        chosen_host_alias = None

    if chosen_host_alias and get_host_spec(chosen_host_alias) is None:
        raise ValueError(f"不支持的服务器：{chosen_host_alias}")

    target_host: dict[str, Any] | None = None
    target_gpu: dict[str, Any] | None = None

    if gpu_index is not None:
        if not chosen_host_alias:
            raise ValueError("指定显卡编号时必须同时指定服务器（ISLAB-32 或 ISLAB-33）")
        for host in cluster["hosts"]:
            if host["alias"] == chosen_host_alias:
                target_host = host
                break
        if not target_host or not target_host["reachable"]:
            raise ValueError(f"无法连接服务器 {chosen_host_alias}")
        for gpu in target_host["gpus"]:
            if gpu["index"] == gpu_index:
                target_gpu = gpu
                break
        if not target_gpu:
            raise ValueError(f"{chosen_host_alias} 上不存在 GPU {gpu_index}")
    else:
        candidate = select_best_gpu(cluster["hosts"], host_alias=chosen_host_alias)
        if not candidate:
            raise ValueError("未检测到可用显卡（请检查 ISLAB-32 / ISLAB-33 SSH 连通性）")
        for host in cluster["hosts"]:
            if host["alias"] == candidate["host"]:
                target_host = host
                break
        for gpu in (target_host or {}).get("gpus", []):
            if gpu["index"] == candidate["gpu_index"]:
                target_gpu = gpu
                break

    assert target_host is not None and target_gpu is not None

    free_mib = int(target_gpu["memory_free_mib"])
    if not force and free_mib < MIN_RECOMMENDED_FREE_MIB:
        free_gib = free_mib / 1024.0
        need_gib = MIN_RECOMMENDED_FREE_MIB / 1024.0
        raise ValueError(
            f"{target_host['alias']} GPU {target_gpu['index']} 当前空闲显存仅 {free_gib:.1f} GiB"
            f"（建议至少 {need_gib:.0f} GiB）；若确认要强行启动，请勾选「强制启动」或更换其他显卡。"
        )

    launch_cmd = build_launch_command(target_gpu["index"], port=int(target_host["port"]))
    rc, stdout, stderr = await _run_ssh(target_host["alias"], launch_cmd, timeout=20)
    if rc != 0:
        raise RuntimeError(f"在 {target_host['alias']} 启动失败：{stderr.strip() or f'退出码 {rc}'}")

    launched_pid: int | None = None
    for line in reversed(stdout.splitlines()):
        text = line.strip()
        if text.isdigit():
            launched_pid = int(text)
            break

    # 启动后自动把中转站上游地址指向新启动的机器，并重置空闲计时
    upstream_url = f"http://{target_host['ip']}:{target_host['port']}"
    relay_snapshot = llm_relay.relay_service.apply_config({"upstream_base_url": upstream_url})
    llm_relay.relay_service.touch_activity()

    await asyncio.sleep(1.2)
    refreshed = await inspect_cluster()
    return {
        "launched": {
            "host": target_host["alias"],
            "ip": target_host["ip"],
            "port": target_host["port"],
            "gpu_index": target_gpu["index"],
            "pid": launched_pid,
            "upstream_base_url": upstream_url,
        },
        "cluster": refreshed,
        "relay": relay_snapshot,
    }


async def stop_remote_llama(host_alias: str | None = None) -> dict[str, Any]:
    """停止指定服务器（或全部受管服务器）上运行中的 llama-server 进程。"""
    cleaned = host_alias.strip() if host_alias else None
    if cleaned and get_host_spec(cleaned) is None:
        raise ValueError(f"不支持的服务器：{cleaned}")

    targets = [spec for spec in MANAGED_HOSTS if not cleaned or spec["alias"] == cleaned]
    pattern = shlex.quote(f"^{LLAMA_SERVER_BIN}")
    stop_script = (
        f"pids=$(pgrep -f {pattern} 2>/dev/null || true); "
        "if [ -z \"$pids\" ]; then echo NONE; exit 0; fi; "
        "kill $pids 2>/dev/null || true; "
        "for i in 1 2 3 4 5 6 7 8 9 10; do "
        f"  rem=$(pgrep -f {pattern} 2>/dev/null || true); "
        "  if [ -z \"$rem\" ]; then break; fi; "
        "  sleep 0.5; "
        "done; "
        f"rem=$(pgrep -f {pattern} 2>/dev/null || true); "
        "if [ -n \"$rem\" ]; then kill -9 $rem 2>/dev/null || true; fi; "
        "echo STOPPED:$pids"
    )

    results = await asyncio.gather(*(_run_ssh(spec["alias"], stop_script, timeout=20) for spec in targets))
    stopped: list[dict[str, Any]] = []
    errors: list[str] = []
    for spec, (rc, stdout, stderr) in zip(targets, results):
        if rc != 0:
            errors.append(f"{spec['alias']}: {stderr.strip() or f'退出码 {rc}'}")
            continue
        for line in stdout.splitlines():
            if line.startswith("STOPPED:"):
                pids = [int(p) for p in line[len("STOPPED:"):].split() if p.isdigit()]
                if pids:
                    stopped.append({"host": spec["alias"], "pids": pids})

    refreshed = await inspect_cluster()
    return {
        "stopped": stopped,
        "errors": errors,
        "cluster": refreshed,
    }


async def read_remote_logs(host_alias: str | None = None, lines: int = 80) -> dict[str, Any]:
    """读取远端 llama-server.log 末尾若干行。"""
    safe_lines = max(10, min(500, int(lines)))
    chosen = host_alias.strip() if host_alias else ""
    if not chosen:
        chosen = MANAGED_HOSTS[0]["alias"]
    if get_host_spec(chosen) is None:
        raise ValueError(f"不支持的服务器：{chosen}")

    quoted_log = shlex.quote(LLAMA_LOG_PATH)
    script = f"if [ -f {quoted_log} ]; then tail -n {safe_lines} {quoted_log}; else echo '(日志文件尚不存在)'; fi"
    rc, stdout, stderr = await _run_ssh(chosen, script, timeout=10)
    if rc != 0:
        raise RuntimeError(f"读取 {chosen} 日志失败：{stderr.strip() or f'退出码 {rc}'}")
    return {
        "host": chosen,
        "log_path": LLAMA_LOG_PATH,
        "content": stdout,
    }


async def check_and_stop_if_idle() -> dict[str, Any] | None:
    """检查中转站是否已空闲超过设定阈值，若是且远端模型仍在运行则自动停止。"""
    global _last_auto_stop, _last_idle_check_mono

    cfg = llm_relay.relay_service.load_config()
    limit_minutes = int(cfg.get("idle_stop_minutes", llm_relay.DEFAULT_IDLE_STOP_MINUTES))
    if limit_minutes <= 0:
        return None

    if llm_relay.relay_service.active_requests > 0:
        llm_relay.relay_service.touch_activity()
        return None

    idle_sec = llm_relay.relay_service.idle_seconds()
    if idle_sec < limit_minutes * 60:
        return None

    # 若已经确认过远端无运行进程且期间没有新活动，避免每分钟都发起 SSH 巡检
    if _last_idle_check_mono >= llm_relay.relay_service.last_activity_mono and (time.monotonic() - _last_idle_check_mono) < 600:
        return None

    _last_idle_check_mono = time.monotonic()
    cluster = await inspect_cluster()
    active = cluster.get("active")
    if not active:
        return None

    # 二次确认巡检期间没有新请求进来
    if llm_relay.relay_service.active_requests > 0 or llm_relay.relay_service.idle_seconds() < limit_minutes * 60:
        return None

    stop_res = await stop_remote_llama(host_alias=active["host"])
    stopped_pids: list[int] = []
    for item in stop_res.get("stopped") or []:
        stopped_pids.extend(item.get("pids") or [])

    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "host": active["host"],
        "pids": stopped_pids,
        "idle_minutes": round(idle_sec / 60.0, 1),
        "threshold_minutes": limit_minutes,
    }
    _last_auto_stop = record
    logger.info(
        "中转站已空闲 %.1f 分钟（阈值 %d 分钟），已自动停止 %s 上的 llama-server（PID %s）",
        record["idle_minutes"],
        limit_minutes,
        active["host"],
        stopped_pids,
    )
    return record


async def idle_stop_watchdog() -> None:
    """后台巡检协程：每分钟检查一次是否需要因空闲自动停止远端 llama-server。"""
    while True:
        await asyncio.sleep(IDLE_CHECK_INTERVAL_SECONDS)
        try:
            await check_and_stop_if_idle()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("远端模型空闲自动停止巡检失败：%s", exc)
