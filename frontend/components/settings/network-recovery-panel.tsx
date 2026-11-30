"use client";

import { FormEvent, useEffect, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { Button, Card, CardHeader, Field } from "../ui/primitives";

type NetworkAction = { at: string; result: string; reason: string };
type RecoverySettings = {
  enabled: boolean;
  reconnect_minutes: number;
  reboot_hours: number;
  reboot_on_wan_down: boolean;
  probe_targets: string[];
};
type NetworkRecovery = {
  enabled: boolean;
  settings: RecoverySettings;
  monitor: {
    interface: string;
    authorized: boolean;
    checked_at: string;
    status: string;
    lan_status: string | null;
    connectivity: string;
    address: string | null;
    gateway: string | null;
    wan_ok: number | null;
    wan_total: number | null;
    outage_seconds: number;
    next_reboot_seconds: number | null;
    reboot_blocked: string | null;
    reboot_streak: number | null;
    last_reconnect: NetworkAction | null;
    last_reboot: NetworkAction | null;
  } | null;
};

const localStatus: Record<string, string> = {
  online: "局域网正常",
  no_carrier: "网卡无物理链路",
  missing_ipv4: "未获得 IPv4 地址",
  missing_route: "缺少默认路由",
  gateway_unreachable: "无法到达网关",
  unknown: "网关未响应探测",
};

const reasonLabel: Record<string, string> = { ...localStatus, wan_down: "外网全部不通" };

const actionResult: Record<string, string> = {
  requested: "已请求",
  success: "成功",
  failed: "执行失败",
  still_offline: "重连后仍未恢复",
};

function actionLabel(action: NetworkAction | null) {
  if (!action) return "无记录";
  const result = actionResult[action.result] ?? action.result;
  const reason = reasonLabel[action.reason];
  return `${new Date(action.at).toLocaleString()} · ${result}${reason ? ` · ${reason}` : ""}`;
}

function duration(seconds: number) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return hours ? `${hours} 小时 ${minutes} 分钟` : `${minutes} 分钟`;
}

function wanLabel(monitor: NonNullable<NetworkRecovery["monitor"]>) {
  if (monitor.wan_ok === null || monitor.wan_ok === undefined) return "未探测（局域网故障）";
  if (monitor.wan_ok > 0) return `外网正常（${monitor.wan_ok}/${monitor.wan_total} 个目标可达）`;
  return `外网全部不通（0/${monitor.wan_total}）`;
}

export function NetworkRecoveryPanel() {
  const [state, setState] = useState<NetworkRecovery | null>(null);
  const [refreshing, setRefreshing] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [saved, setSaved] = useState("");
  const [form, setForm] = useState({ reconnect: "5", reboot: "5", wan: true, targets: "" });
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    // 取消旧的轮询请求，避免其响应覆盖刚保存的设置。
    if (busy) return;
    async function refresh() {
      try {
        const result = await apiFetch<NetworkRecovery>(API_PATHS.networkRecovery, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setState(result);
          setRefreshing(Date.now());
          setError("");
        }
      } catch (error) {
        if (!controller.signal.aborted) setError(error instanceof Error ? error.message : "读取设置失败");
      }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 30_000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [busy]);

  // 表单未修改时跟随服务端配置，避免轮询覆盖正在编辑的内容。
  useEffect(() => {
    if (!state || dirty) return;
    const settings = state.settings;
    setForm({
      reconnect: String(settings.reconnect_minutes),
      reboot: String(settings.reboot_hours),
      wan: settings.reboot_on_wan_down,
      targets: settings.probe_targets.join("\n"),
    });
  }, [state, dirty]);

  async function save(body: Partial<RecoverySettings>, message: string) {
    setBusy(true);
    setSaveError("");
    setSaved("");
    try {
      setState(await apiFetch<NetworkRecovery>(API_PATHS.networkRecovery, { method: "PUT", body: jsonBody(body) }));
      setDirty(false);
      setSaved(message);
    } catch (error) {
      setSaveError(error instanceof Error ? error.message : "保存设置失败");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void save({
      reconnect_minutes: Number(form.reconnect),
      reboot_hours: Number(form.reboot),
      reboot_on_wan_down: form.wan,
      probe_targets: form.targets.split("\n").map(line => line.trim()).filter(Boolean),
    }, "已保存，下一分钟的巡检开始生效");
  }

  function edit(patch: Partial<typeof form>) {
    setForm(current => ({ ...current, ...patch }));
    setDirty(true);
    setSaved("");
  }

  const monitor = state?.monitor;
  const stale = monitor && refreshing - Date.parse(monitor.checked_at) > 180_000;
  const recovering = monitor && monitor.authorized && state?.enabled && !stale;
  const outage = monitor?.outage_seconds ?? 0;
  const settings = state?.settings;

  return (
    <Card>
      <CardHeader
        title="本机网络恢复"
        description={settings
          ? `每分钟检查网卡、网关和外网。连续断网 ${settings.reconnect_minutes} 分钟后重连网卡，持续断网满 ${settings.reboot_hours} 小时自动重启整机；重启后仍断网则下次等待时长翻倍，24 小时内最多重启 3 次。网络正常时从不重启。`
          : "每分钟检查网卡、网关和外网，仅在确认长时间断网时重连或重启。"}
      />
      {!state && !error && <p className="card-footer-note">正在读取巡检状态…</p>}
      {state && (
        <>
          <p role="status" className="card-footer-note">
            {recovering ? "自动恢复已启用" : stale ? "巡检状态已超过 3 分钟未更新" : !monitor ? "巡检尚未运行" : !monitor.authorized ? "巡检已运行，等待系统管理员执行 sudo 授权（见 spec.md「本机网络恢复」）" : "自动恢复已暂停"}
          </p>
          {monitor && (
            <dl>
              <dt>最近检查</dt>
              <dd>{new Date(monitor.checked_at).toLocaleString()} · {monitor.interface}</dd>
              <dt>局域网</dt>
              <dd>{localStatus[monitor.lan_status ?? monitor.status] ?? "未知"} · {monitor.address ?? "无地址"} / 网关 {monitor.gateway ?? "无"}</dd>
              <dt>外网</dt>
              <dd>{wanLabel(monitor)}</dd>
              {outage > 0 && <><dt>连续断网</dt><dd>{duration(outage)}</dd></>}
              {outage > 0 && (
                <>
                  <dt>自动重启</dt>
                  <dd>
                    {monitor.reboot_blocked === "wan_disabled" ? "仅外网中断，按设置不重启"
                      : monitor.reboot_blocked === "rate_limited" ? "24 小时内已重启 3 次，暂缓重启"
                        : monitor.next_reboot_seconds !== null ? `约 ${duration(monitor.next_reboot_seconds)}后` : "—"}
                  </dd>
                </>
              )}
              <dt>上次重连</dt>
              <dd>{actionLabel(monitor.last_reconnect)}</dd>
              <dt>上次自动重启</dt>
              <dd>{actionLabel(monitor.last_reboot)}</dd>
            </dl>
          )}
          <Button
            variant="secondary"
            onClick={() => void save({ enabled: !state.enabled }, state.enabled ? "已暂停自动恢复" : "已启用自动恢复")}
            disabled={busy}
          >
            {busy ? "正在保存…" : state.enabled ? "暂停自动恢复" : "启用自动恢复"}
          </Button>

          <form onSubmit={submit} style={{ display: "grid", gap: 12, marginTop: 16 }}>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 12 }}>
              <Field label="断网多久后重连网卡（分钟）" hint="1–60，也是确认断网的观察期">
                <input type="number" min={1} max={60} required value={form.reconnect} disabled={busy}
                  onChange={event => edit({ reconnect: event.target.value })} />
              </Field>
              <Field label="断网多久后重启整机（小时）" hint="1–48，重启无效时下次翻倍，最长 48 小时">
                <input type="number" min={1} max={48} required value={form.reboot} disabled={busy}
                  onChange={event => edit({ reboot: event.target.value })} />
              </Field>
            </div>
            <label className="check-choice">
              <input type="checkbox" role="switch" checked={form.wan} disabled={busy}
                onChange={event => edit({ wan: event.currentTarget.checked })} />
              局域网正常但外网全部不通时也允许重启
            </label>
            <Field label="外网探测目标" hint="每行一个，http(s) 地址或 主机:端口，最多 8 个；任意一个可达即视为有网">
              <textarea rows={5} required value={form.targets} disabled={busy} spellCheck={false}
                onChange={event => edit({ targets: event.target.value })} />
            </Field>
            <div>
              <Button type="submit" disabled={busy || !dirty}>{busy ? "正在保存…" : "保存设置"}</Button>
            </div>
          </form>
        </>
      )}
      {saved && <p role="status" className="card-footer-note">{saved}</p>}
      {error && <p role="alert" className="card-footer-note">{error}</p>}
      {saveError && <p role="alert" className="card-footer-note">{saveError}</p>}
    </Card>
  );
}
