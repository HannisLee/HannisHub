"""定期检查主网卡与外网，由本机 systemd 执行网络恢复。

本文件同时被 Hub（读取配置与状态）和用户级 timer（`/usr/bin/python3` 直接执行）使用，
因此只能依赖 Python 3.10 标准库，不得导入项目内其他模块。
"""

import json
import os
import pwd
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

SETTINGS_SECTION = "network_recovery"
MAX_SAMPLE_GAP = 3 * 60
RECONNECT_INTERVAL = 15 * 60
# 同一次长时间断网中，每次重启无效后下一次的等待时长翻倍，最长不超过 48 小时。
MAX_REBOOT_DELAY = 48 * 60 * 60
REBOOT_WINDOW = 24 * 60 * 60
MAX_REBOOTS_PER_WINDOW = 3
PROBE_TIMEOUT = 5
AUTHORIZATION = Path("/etc/hannishub-network/authorized")
RECONNECT = ("/usr/bin/systemctl", "--system", "start", "hannishub-network-reconnect.service")
REBOOT = ("/usr/bin/systemctl", "--system", "--no-block", "reboot")

# 外网探测目标：HTTP(S) 地址发起请求，`主机:端口` 发起 TCP 连接，任意一个成功即视为外网可用。
DEFAULT_PROBE_TARGETS = [
    "http://connectivitycheck.gstatic.com/generate_204",
    "http://www.msftconnecttest.com/connecttest.txt",
    "1.1.1.1:443",
    "8.8.8.8:53",
    "223.5.5.5:53",
]
DEFAULTS = {
    "enabled": True,
    "reconnect_minutes": 5,
    "reboot_hours": 5,
    "reboot_on_wan_down": True,
    "probe_targets": DEFAULT_PROBE_TARGETS,
}
LIMITS = {"reconnect_minutes": (1, 60), "reboot_hours": (1, 48)}
MAX_PROBE_TARGETS = 8
LAN_FAILURES = {"no_carrier", "missing_ipv4", "missing_route", "gateway_unreachable"}


def state_path() -> Path:
    return Path.home() / ".local/state/hannishub-network/status.json"


def read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_target(target: str):
    """返回 ("http", url) 或 ("tcp", (主机, 端口))；格式不合法时抛出 ValueError。"""
    target = target.strip()
    if not target or len(target) > 200 or any(ch.isspace() for ch in target):
        raise ValueError(f"探测目标格式不正确：{target!r}")
    if target.startswith(("http://", "https://")):
        return "http", target
    host, sep, port = target.rpartition(":")
    host = host.strip("[]")
    if not sep or not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"探测目标需为 http(s) 地址或 主机:端口：{target!r}")
    return "tcp", (host, int(port))


def normalize_config(raw) -> dict:
    """把 settings.json 中的配置区段补齐默认值；非法值回退为默认值，供巡检和 Hub 共用。"""
    raw = raw if isinstance(raw, dict) else {}
    config = dict(DEFAULTS)
    if isinstance(raw.get("enabled"), bool):
        config["enabled"] = raw["enabled"]
    if isinstance(raw.get("reboot_on_wan_down"), bool):
        config["reboot_on_wan_down"] = raw["reboot_on_wan_down"]
    for key, (low, high) in LIMITS.items():
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high:
            config[key] = value
    targets = raw.get("probe_targets")
    if isinstance(targets, list) and 0 < len(targets) <= MAX_PROBE_TARGETS:
        try:
            for target in targets:
                parse_target(target)
            config["probe_targets"] = [target.strip() for target in targets]
        except (ValueError, AttributeError):
            pass
    config["revision"] = raw.get("revision", "") if isinstance(raw.get("revision"), str) else ""
    return config


def run(*args: str, timeout: int = 5) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def ip_data(*args: str) -> list:
    result = run("/usr/bin/ip", "-j", *args)
    if result.returncode:
        raise OSError("ip 查询失败")
    return json.loads(result.stdout)


def inspect_link(interface: str) -> dict:
    sample = {"link": False, "address": None, "gateway": None, "connectivity": "unknown"}
    # NetworkManager 的外网探测结果仅用于诊断，读取失败不影响本机巡检。
    try:
        result = run("/usr/bin/nmcli", "-t", "networking", "connectivity")
        if result.returncode == 0:
            sample["connectivity"] = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        links = ip_data("link", "show", "dev", interface)
        sample["link"] = "LOWER_UP" in links[0]["flags"]
        if not sample["link"]:
            return {**sample, "status": "no_carrier"}
        addresses = ip_data("-4", "addr", "show", "dev", interface, "scope", "global")
        for address in addresses[0]["addr_info"]:
            if address.get("preferred_life_time") != 0 and not address["local"].startswith("169.254."):
                sample["address"] = address["local"]
                break
        routes = ip_data("-4", "route", "show", "default", "dev", interface)
        sample["gateway"] = next((route["gateway"] for route in routes if "gateway" in route), None)
        if not sample["address"] or not sample["gateway"]:
            return {**sample, "status": "missing_ipv4" if not sample["address"] else "missing_route"}
        gateway = sample["gateway"]
        ping = run("/usr/bin/ping", "-n", "-c", "1", "-W", "4", "-I", interface, gateway, timeout=6)
        if ping.returncode == 0:
            return {**sample, "status": "online"}
        # 网关可能禁止 ICMP。只有邻居解析明确失败时才判定本地网络故障。
        neighbors = ip_data("-4", "neigh", "show", "to", gateway, "dev", interface)
        if any("FAILED" in neighbor.get("state", ()) for neighbor in neighbors):
            return {**sample, "status": "gateway_unreachable"}
        if any(neighbor.get("lladdr") for neighbor in neighbors):
            return {**sample, "status": "online"}
    except (OSError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired):
        pass
    return {**sample, "status": "unknown"}


def probe_one(target: str) -> bool:
    try:
        kind, value = parse_target(target)
        if kind == "tcp":
            with socket.create_connection(value, timeout=PROBE_TIMEOUT):
                return True
        # 不走环境变量里的代理，确保测的是本机直连出口；收到任何 HTTP 响应即说明外网可达。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(value, method="GET", headers={"User-Agent": "hannishub-network-check"})
        with opener.open(request, timeout=PROBE_TIMEOUT) as response:
            response.read(64)
        return True
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def probe_wan(targets: list) -> int:
    """并行探测全部外网目标，返回成功数量。"""
    if not targets:
        return 0
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        return sum(pool.map(probe_one, targets))


def inspect(interface: str, targets: list) -> dict:
    sample = inspect_link(interface)
    sample["lan_status"] = sample["status"]
    sample["wan_ok"] = None
    sample["wan_total"] = len(targets)
    if sample["status"] in LAN_FAILURES:
        return sample
    sample["wan_ok"] = probe_wan(targets)
    if sample["wan_ok"]:
        sample["status"] = "online"
    else:
        # 局域网正常或无法确认、但所有外网目标都不通，视为外网中断。
        sample["status"] = "wan_down"
    return sample


def reboot_delay(config: dict, streak: int) -> float:
    """本轮断网需要持续多久才重启；前几次重启无效时逐次翻倍。"""
    return min(config["reboot_hours"] * 3600 * 2 ** min(streak, 6), MAX_REBOOT_DELAY)


def decide(state: dict, status: str, now: float, boot: str, config: dict, wall: float) -> str | None:
    """根据本次采样更新断网计时并返回需要执行的动作（reconnect / reboot / None）。

    `now` 为单调时钟（同一次开机内计时），`wall` 为系统时间（跨重启统计重启次数）。
    """
    previous_time = state.get("sample_time")
    if (
        state.get("boot") != boot
        or state.get("revision") != config["revision"]
        or not isinstance(previous_time, (int, float))
        or not 0 <= now - previous_time <= MAX_SAMPLE_GAP
    ):
        state.pop("outage_start", None)
        state.pop("reconnect_time", None)
        if state.get("boot") != boot:
            state.pop("reboot_queued", None)
    state.update(boot=boot, revision=config["revision"], sample_time=now)
    state["next_reboot_seconds"] = None
    state["reboot_blocked"] = None
    history = [t for t in state.get("reboot_history", []) if isinstance(t, (int, float)) and 0 <= wall - t < REBOOT_WINDOW]
    state["reboot_history"] = history
    if status == "online":
        # 网络恢复过就说明之前的重启有效或故障已自愈，翻倍计数归零。
        state["reboot_streak"] = 0
    if not config["enabled"] or status in {"online", "unknown"}:
        state.pop("outage_start", None)
        state.pop("reconnect_time", None)
        return None
    elapsed = now - state.setdefault("outage_start", now)
    if state.get("reboot_queued"):
        return None
    can_reboot = status != "wan_down" or config["reboot_on_wan_down"]
    if can_reboot:
        delay = reboot_delay(config, state.get("reboot_streak", 0))
        state["next_reboot_seconds"] = max(0, round(delay - elapsed))
        if len(history) >= MAX_REBOOTS_PER_WINDOW:
            state["reboot_blocked"] = "rate_limited"
        elif elapsed >= delay:
            return "reboot"
    else:
        state["reboot_blocked"] = "wan_disabled"
    last_reconnect = state.get("reconnect_time")
    if (
        status != "no_carrier"
        and elapsed >= config["reconnect_minutes"] * 60
        and (last_reconnect is None or now - last_reconnect >= RECONNECT_INTERVAL)
    ):
        return "reconnect"
    return None


def set_action(state: dict, action: str, result: str, reason: str) -> None:
    state[f"last_{action}"] = {"result": result, "at": state["checked_at"], "reason": reason}
    print(f"{state['interface']} {action} {result} ({reason})", flush=True)


def save(path: Path, state: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def main(settings: Path, interface: str, path: Path) -> None:
    data = read_object(settings)
    config = normalize_config(data.get(SETTINGS_SECTION))
    # 配置文件读不到时只观测，避免在配置损坏时执行破坏性操作。
    if not data:
        config["enabled"] = False
    try:
        authorized = AUTHORIZATION.read_text().strip() == f"{pwd.getpwuid(os.getuid()).pw_name} {interface}"
    except OSError:
        authorized = False
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    now = time.monotonic()
    state = read_object(path)
    sample = inspect(interface, config["probe_targets"])
    if state.get("status") != sample["status"] or state.get("connectivity") != sample["connectivity"]:
        print(
            f"{interface} {sample['status']} lan={sample['lan_status']} "
            f"wan={sample['wan_ok']}/{sample['wan_total']} connectivity={sample['connectivity']}",
            flush=True,
        )
    state.update(sample, interface=interface, authorized=authorized, checked_at=datetime.now(timezone.utc).isoformat())
    action = decide(state, sample["status"], now, boot, {**config, "enabled": config["enabled"] and authorized}, time.time())
    state["outage_seconds"] = round(now - state["outage_start"]) if "outage_start" in state else 0

    if action == "reconnect":
        state["reconnect_time"] = now
    if action == "reboot":
        # 先落盘，以便关机时仍能保留原因与翻倍计数。
        state["reboot_history"].append(time.time())
        state["reboot_streak"] = state.get("reboot_streak", 0) + 1
        set_action(state, action, "requested", sample["status"])
        save(path, state)
    if action:
        command = RECONNECT if action == "reconnect" else REBOOT
        try:
            result = run("/usr/bin/sudo", "-n", *command, timeout=65)
            success = result.returncode == 0
            if not success:
                print(result.stderr.strip(), flush=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(error, flush=True)
            success = False
        if action == "reboot":
            state["reboot_queued"] = success
            if not success:
                # 重启没执行成功，不计入翻倍与频率限制。
                state["reboot_history"].pop()
                state["reboot_streak"] -= 1
        elif success:
            recovered = inspect(interface, config["probe_targets"])
            state.update(recovered)
            if recovered["status"] == "online":
                state.pop("outage_start", None)
                state.pop("reconnect_time", None)
                state["outage_seconds"] = 0
                state["next_reboot_seconds"] = None
                state["reboot_streak"] = 0
        result_name = "failed" if not success else "success"
        if action == "reconnect" and success and state["status"] != "online":
            result_name = "still_offline"
        set_action(state, action, result_name, sample["status"])
    save(path, state)


if __name__ == "__main__":
    settings_file, monitored_interface = sys.argv[1:]
    main(Path(settings_file), monitored_interface, state_path())
