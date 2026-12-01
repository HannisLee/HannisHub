"use client";

import { FormEvent, useEffect, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { Button, Card, CardHeader, Field } from "../ui/primitives";

type NotifySettings = {
  enabled: boolean;
  in_app_enabled: boolean;
  desktop_enabled: boolean;
  email_enabled: boolean;
  email_to: string[];
  cooldown_seconds: number;
  email_delay_minutes: number;
  email_cooldown_seconds: number;
  agently_cli_path: string;
};

type EmailStatus = {
  available: boolean;
  binary: string;
  email: string;
  daily_send_quota: number | null;
  error: string;
};

type NotifyRecord = {
  id: string;
  at: number;
  session_id: string;
  session_title: string;
  tool_label: string;
  event: "completed" | "attention";
  event_label: string;
  title: string;
  summary: string;
  source: string;
  in_app: string;
  email: string;
  email_error: string;
};

type NotifyPayload = {
  settings: NotifySettings;
  email_status: EmailStatus;
  history: NotifyRecord[];
};

function formatChannelStatus(value: string, err?: string): string {
  if (value.startsWith("sent:")) return `已推送（${value.slice(5)} 会话）`;
  if (value.startsWith("pending:")) return `待发（${value.slice(8)} 内未查看则发送）`;
  if (value === "cancelled_viewed") return "已取消（已查看）";
  if (value === "superseded") return "已合并到后续提醒";
  if (value === "sent") return "已发送";
  if (value === "queued") return "发送中";
  if (value === "cooldown") return "冷却跳过";
  if (value === "disabled") return "已关闭";
  if (value === "no_recipients") return "未填收件人";
  if (value === "failed") return err ? `失败：${err}` : "发送失败";
  return value || "—";
}

export function TerminalNotifyPanel() {
  const [data, setData] = useState<NotifyPayload | null>(null);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState<"" | "in_app" | "email">("");
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [dirty, setDirty] = useState(false);
  const [form, setForm] = useState({
    enabled: true,
    in_app_enabled: true,
    desktop_enabled: true,
    email_enabled: false,
    email_to: "",
    cooldown_seconds: "30",
    email_delay_minutes: "30",
    email_cooldown_seconds: "180",
    agently_cli_path: "",
  });

  function syncForm(settings: NotifySettings) {
    setForm({
      enabled: settings.enabled,
      in_app_enabled: settings.in_app_enabled,
      desktop_enabled: settings.desktop_enabled,
      email_enabled: settings.email_enabled,
      email_to: settings.email_to.join("\n"),
      cooldown_seconds: String(settings.cooldown_seconds),
      email_delay_minutes: String(settings.email_delay_minutes),
      email_cooldown_seconds: String(settings.email_cooldown_seconds),
      agently_cli_path: settings.agently_cli_path,
    });
  }

  async function refresh() {
    try {
      const result = await apiFetch<NotifyPayload>(`${API_PATHS.terminalNotify}/settings`, { cache: "no-store" });
      setData(result);
      syncForm(result.settings);
      setDirty(false);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取终端提醒设置失败");
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  function edit(patch: Partial<typeof form>) {
    setForm(current => ({ ...current, ...patch }));
    setDirty(true);
    setStatus("");
    setError("");
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setStatus("");
    try {
      const result = await apiFetch<NotifyPayload>(`${API_PATHS.terminalNotify}/settings`, {
        method: "PUT",
        body: jsonBody({
          enabled: form.enabled,
          in_app_enabled: form.in_app_enabled,
          desktop_enabled: form.desktop_enabled,
          email_enabled: form.email_enabled,
          email_to: form.email_to,
          cooldown_seconds: Number(form.cooldown_seconds),
          email_delay_minutes: Number(form.email_delay_minutes),
          email_cooldown_seconds: Number(form.email_cooldown_seconds),
          agently_cli_path: form.agently_cli_path.trim(),
        }),
      });
      setData(result);
      syncForm(result.settings);
      setDirty(false);
      setStatus("终端任务提醒设置已保存。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存终端提醒设置失败");
    } finally {
      setBusy(false);
    }
  }

  async function sendTest(channel: "in_app" | "email") {
    setTesting(channel);
    setError("");
    setStatus("");
    try {
      const result = await apiFetch<{ ok: boolean; record: NotifyRecord }>(`${API_PATHS.terminalNotify}/test`, {
        method: "POST",
        body: jsonBody({ channel }),
      });
      if (channel === "email") {
        if (result.record.email === "sent") {
          setStatus("测试邮件已提交发送（Agent Mail CLI），请稍候查收收件箱。");
        } else {
          setError(result.record.email_error || `测试邮件未发送：${formatChannelStatus(result.record.email)}`);
        }
      } else {
        setStatus(`已触发站内与桌面测试提醒（${formatChannelStatus(result.record.in_app)}）。`);
      }
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送测试提醒失败");
    } finally {
      setTesting("");
    }
  }

  const emailStatus = data?.email_status;
  const history = data?.history ?? [];

  return (
    <Card>
      <CardHeader
        title="终端任务完成提醒"
        description="监测 Claude Code、Codex、Agy 及远端 SSH（OSC 9 / 777）任务完成或等待确认事件，支持站内/桌面提醒与 Agent Mail CLI 邮件通知。"
      />

      {!data && !error ? <p className="card-footer-note">正在读取终端提醒设置…</p> : null}

      {data ? (
        <form onSubmit={submit} style={{ display: "grid", gap: 14 }}>
          <label className="check-choice">
            <input
              type="checkbox"
              role="switch"
              checked={form.enabled}
              disabled={busy}
              onChange={event => edit({ enabled: event.currentTarget.checked })}
            />
            启用终端任务完成监测与提醒
          </label>

          <div style={{ display: "grid", gap: 10, paddingTop: 6, borderTop: "1px solid var(--border)" }}>
            <strong>一、站内与桌面提醒</strong>
            <label className="check-choice">
              <input
                type="checkbox"
                role="switch"
                checked={form.in_app_enabled}
                disabled={busy || !form.enabled}
                onChange={event => edit({ in_app_enabled: event.currentTarget.checked })}
              />
              站内横幅弹窗、提示音与终端标签页完成标记
            </label>
            <label className="check-choice">
              <input
                type="checkbox"
                role="switch"
                checked={form.desktop_enabled}
                disabled={busy || !form.enabled}
                onChange={event => edit({ desktop_enabled: event.currentTarget.checked })}
              />
              页面不在前台时同时弹出浏览器桌面通知
            </label>
            <div style={{ maxWidth: 280 }}>
              <Field label="同一终端站内冷却（秒）" hint="0–3600，防止短时间内连续触发">
                <input
                  type="number"
                  min={0}
                  max={3600}
                  value={form.cooldown_seconds}
                  disabled={busy}
                  onChange={event => edit({ cooldown_seconds: event.target.value })}
                />
              </Field>
            </div>
          </div>

          <div style={{ display: "grid", gap: 10, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
            <strong>二、邮件提醒（Agent Mail CLI）</strong>
            <p className="card-footer-note" role="status" style={{ margin: 0 }}>
              {emailStatus?.available
                ? `Agent Mail CLI 已就绪 · 发件邮箱：${emailStatus.email}${emailStatus.daily_send_quota ? ` · 每日限额 ${emailStatus.daily_send_quota} 封` : ""}`
                : `Agent Mail CLI 不可用：${emailStatus?.error || "尚未安装或未完成 OAuth 授权"}`}
            </p>
            <label className="check-choice">
              <input
                type="checkbox"
                role="switch"
                checked={form.email_enabled}
                disabled={busy || !form.enabled}
                onChange={event => edit({ email_enabled: event.currentTarget.checked })}
              />
              任务完成后若长时间未查看，则延迟发送邮件补发提醒
            </label>
            <Field label="收件邮箱" hint="每行一个（或用逗号分隔），最多 20 个">
              <textarea
                rows={2}
                placeholder="例如：lh253514942@gmail.com"
                value={form.email_to}
                disabled={busy}
                spellCheck={false}
                onChange={event => edit({ email_to: event.target.value })}
              />
            </Field>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 }}>
              <Field label="未查看延迟发信（分钟）" hint="默认 30 分钟；期间若查看或操作该终端则自动取消，0 表示立即发">
                <input
                  type="number"
                  min={0}
                  max={1440}
                  value={form.email_delay_minutes}
                  disabled={busy}
                  onChange={event => edit({ email_delay_minutes: event.target.value })}
                />
              </Field>
              <Field label="同一终端邮件冷却（秒）" hint="0–86400，防止重复发送消耗每日配额">
                <input
                  type="number"
                  min={0}
                  max={86400}
                  value={form.email_cooldown_seconds}
                  disabled={busy}
                  onChange={event => edit({ email_cooldown_seconds: event.target.value })}
                />
              </Field>
              <Field label="agently-cli 路径（可选）" hint={emailStatus?.binary ? `当前检测：${emailStatus.binary}` : "留空则自动探测 PATH 与 nvm 目录"}>
                <input
                  type="text"
                  placeholder="留空自动探测"
                  value={form.agently_cli_path}
                  disabled={busy}
                  spellCheck={false}
                  onChange={event => edit({ agently_cli_path: event.target.value })}
                />
              </Field>
            </div>
          </div>

          <div className="row-actions">
            <Button type="submit" disabled={busy || !dirty}>{busy ? "正在保存…" : "保存提醒设置"}</Button>
            <Button type="button" variant="secondary" disabled={busy || testing !== ""} onClick={() => void sendTest("in_app")}>
              {testing === "in_app" ? "发送中…" : "测试站内提醒"}
            </Button>
            <Button type="button" variant="secondary" disabled={busy || testing !== ""} onClick={() => void sendTest("email")}>
              {testing === "email" ? "发送中…" : "发送测试邮件"}
            </Button>
          </div>

          <details style={{ marginTop: 4 }}>
            <summary style={{ cursor: "pointer", fontSize: "0.9rem", color: "var(--muted)" }}>
              远端 SSH 服务器穿透说明 &amp; 最近提醒记录（{history.length}）
            </summary>
            <div style={{ display: "grid", gap: 10, marginTop: 10 }}>
              <p className="card-footer-note" style={{ margin: 0 }}>
                本机终端的 Claude Code / Codex 已自动配置 Hook；若在网页终端内 SSH 到其他服务器，可在远端命令结束或 Hook 中输出标准 OSC 9 序列穿透回来：
              </p>
              <pre style={{ margin: 0, padding: "8px 10px", borderRadius: 8, background: "var(--surface-2, rgba(0,0,0,0.06))", overflowX: "auto", fontSize: "0.82rem" }}>
                {"printf '\\033]9;任务已完成\\007'"}
              </pre>
              {history.length ? (
                <div style={{ display: "grid", gap: 6, fontSize: "0.85rem" }}>
                  {history.slice(0, 6).map(item => (
                    <div key={item.id} style={{ padding: "6px 8px", borderRadius: 6, border: "1px solid var(--border)" }}>
                      <div>
                        <strong>{item.title}</strong>{" "}
                        <span style={{ color: "var(--muted)" }}>({new Date(item.at * 1000).toLocaleTimeString()})</span>
                      </div>
                      <div style={{ color: "var(--muted)" }}>{item.summary}</div>
                      <div style={{ color: "var(--muted)", fontSize: "0.8rem" }}>
                        站内：{formatChannelStatus(item.in_app)} · 邮件：{formatChannelStatus(item.email, item.email_error)}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="card-footer-note" style={{ margin: 0 }}>暂无触发记录。</p>
              )}
            </div>
          </details>
        </form>
      ) : null}

      {status ? <p role="status" className="card-footer-note">{status}</p> : null}
      {error ? <p role="alert" className="card-footer-note">{error}</p> : null}
    </Card>
  );
}
