"use client";

import { useCallback, useEffect, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { errorMessage, formatDate } from "../../lib/format";
import { Badge, Button, Card, CardHeader, ErrorState } from "../ui/primitives";

type RemoteGpu = {
  index: number;
  name: string;
  memory_used_mib: number;
  memory_total_mib: number;
  memory_free_mib: number;
  utilization_pct: number;
  enough_vram: boolean;
};

type RemoteProcess = {
  pid: number;
  gpu_index: number | null;
  memory_used_mib: number | null;
  command: string;
};

type RemoteHost = {
  alias: string;
  ip: string;
  port: number;
  reachable: boolean;
  error: string | null;
  gpus: RemoteGpu[];
  processes: RemoteProcess[];
  running: boolean;
  health: string;
};

type RemoteActive = {
  host: string;
  ip: string;
  port: number;
  pid: number;
  gpu_index: number | null;
  memory_used_mib: number | null;
  health: string;
  upstream_base_url: string;
};

type RemoteRecommended = {
  host: string;
  ip: string;
  port: number;
  gpu_index: number;
  gpu_name: string;
  memory_free_mib: number;
  memory_total_mib: number;
  utilization_pct: number;
  enough_vram: boolean;
};

type LastAutoStop = {
  at: string;
  host: string;
  pids: number[];
  idle_minutes: number;
  threshold_minutes: number;
};

type ClusterSnapshot = {
  model_alias: string;
  min_recommended_free_mib: number;
  hosts: RemoteHost[];
  active: RemoteActive | null;
  recommended: RemoteRecommended | null;
  idle_stop_minutes: number;
  idle_seconds: number;
  last_auto_stop: LastAutoStop | null;
};

type StartResponse = {
  launched: {
    host: string;
    ip: string;
    port: number;
    gpu_index: number;
    pid: number | null;
    upstream_base_url: string;
  };
  cluster: ClusterSnapshot;
};

type StopResponse = {
  stopped: Array<{ host: string; pids: number[] }>;
  errors: string[];
  cluster: ClusterSnapshot;
};

type LogsResponse = {
  host: string;
  log_path: string;
  content: string;
};

function formatGiB(mib: number): string {
  return `${(mib / 1024).toFixed(1)}G`;
}

function healthLabel(health: string): { text: string; tone: "success" | "warning" | "neutral" } {
  if (health === "ready") return { text: "已就绪", tone: "success" };
  if (health === "loading") return { text: "模型加载中", tone: "warning" };
  if (health === "starting") return { text: "启动中", tone: "warning" };
  return { text: "未运行", tone: "neutral" };
}

export function RelayRemoteCard({ onUpstreamChanged }: { onUpstreamChanged: () => void }) {
  const [cluster, setCluster] = useState<ClusterSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [busyAction, setBusyAction] = useState<"start" | "stop" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState<{ host: string; gpuIndex: number } | null>(null);
  const [forceStart, setForceStart] = useState(false);

  // 日志面板
  const [showLogs, setShowLogs] = useState(false);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsText, setLogsText] = useState("");

  const fetchCluster = useCallback(async (silent = false) => {
    if (!silent) setRefreshing(true);
    try {
      const data = await apiFetch<ClusterSnapshot>(`${API_PATHS.llmRelay}/remote/status`);
      setCluster(data);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  const fetchLogs = useCallback(async (hostAlias?: string) => {
    setLogsLoading(true);
    try {
      const query = hostAlias ? `?host=${encodeURIComponent(hostAlias)}&lines=80` : "?lines=80";
      const data = await apiFetch<LogsResponse>(`${API_PATHS.llmRelay}/remote/logs${query}`);
      setLogsText(data.content || "(日志为空)");
    } catch (err) {
      setLogsText(`读取日志失败：${errorMessage(err)}`);
    } finally {
      setLogsLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchCluster(true);
  }, [fetchCluster]);

  // 模型处于启动/加载阶段时每 4 秒自动刷新一次，就绪后停止高频轮询
  useEffect(() => {
    const health = cluster?.active?.health;
    if (health !== "loading" && health !== "starting") return;
    const timer = window.setInterval(() => {
      void fetchCluster(true);
    }, 4000);
    return () => window.clearInterval(timer);
  }, [cluster?.active?.health, fetchCluster]);

  async function handleStart() {
    setBusyAction("start");
    setError("");
    setNotice("");
    try {
      const res = await apiFetch<StartResponse>(`${API_PATHS.llmRelay}/remote/start`, {
        method: "POST",
        body: jsonBody({
          host: selected?.host ?? null,
          gpu_index: selected ? selected.gpuIndex : null,
          force: forceStart,
        }),
      });
      setCluster(res.cluster);
      setSelected(null);
      setForceStart(false);
      setNotice(
        `已在 ${res.launched.host} GPU ${res.launched.gpu_index} 启动 llama-server`
        + (res.launched.pid ? `（PID ${res.launched.pid}）` : "")
        + `，中转地址已自动切换至 ${res.launched.upstream_base_url}。`,
      );
      onUpstreamChanged();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function handleStop() {
    setBusyAction("stop");
    setError("");
    setNotice("");
    try {
      const res = await apiFetch<StopResponse>(`${API_PATHS.llmRelay}/remote/stop`, {
        method: "POST",
        body: jsonBody({ host: cluster?.active?.host ?? null }),
      });
      setCluster(res.cluster);
      if (res.errors.length > 0) {
        setError(res.errors.join("；"));
      }
      if (res.stopped.length > 0) {
        const summary = res.stopped.map(item => `${item.host} (PID ${item.pids.join(", ")})`).join("、");
        setNotice(`已停止远端模型进程：${summary}。`);
      } else {
        setNotice("当前没有运行中的 llama-server 进程。");
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusyAction(null);
    }
  }

  function toggleLogs() {
    const next = !showLogs;
    setShowLogs(next);
    if (next) {
      void fetchLogs(cluster?.active?.host);
    }
  }

  const active = cluster?.active ?? null;
  const recommended = cluster?.recommended ?? null;
  const badgeInfo = active ? healthLabel(active.health) : { text: "未运行", tone: "neutral" as const };

  // 判断当前待启动目标是否空闲显存不足，决定是否显示「强制启动」勾选
  let targetFreeMib: number | null = null;
  if (selected && cluster) {
    const h = cluster.hosts.find(item => item.alias === selected.host);
    const g = h?.gpus.find(item => item.index === selected.gpuIndex);
    if (g) targetFreeMib = g.memory_free_mib;
  } else if (recommended) {
    targetFreeMib = recommended.memory_free_mib;
  }
  const minNeedMib = cluster?.min_recommended_free_mib ?? 40000;
  const targetLowVram = !active && targetFreeMib !== null && targetFreeMib < minNeedMib;

  const startButtonLabel = busyAction === "start"
    ? "启动中…"
    : selected
      ? `在 ${selected.host} GPU ${selected.gpuIndex} 启动`
      : recommended
        ? `自动选卡启动（${recommended.host} GPU ${recommended.gpu_index}）`
        : "自动选卡启动";

  return (
    <Card>
      <CardHeader
        title="远端模型服务（ISLAB-32 / ISLAB-33）"
        description={active
          ? `当前运行于 ${active.host}（${active.ip}:${active.port}）`
            + (active.gpu_index !== null ? ` · GPU ${active.gpu_index}` : "")
            + ` · PID ${active.pid}；模型 ${cluster?.model_alias ?? "Qwen4-35B-A3B-Uncensored"}。`
          : "按需在 ISLAB-32 或 ISLAB-33 上自动选空闲显存最多的卡启动 Qwen4-35B-A3B，用完即停，启动后自动同步中转站地址。"}
        titleActions={
          <Badge tone={badgeInfo.tone}>
            {active ? `${badgeInfo.text} · ${active.host}` : badgeInfo.text}
          </Badge>
        }
        actions={
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            {active ? (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={busyAction !== null}
                onClick={() => void handleStop()}
              >
                {busyAction === "stop" ? "停止中…" : "停止服务"}
              </Button>
            ) : (
              <Button
                type="button"
                variant="primary"
                size="sm"
                disabled={busyAction !== null || loading || !recommended}
                onClick={() => void handleStart()}
              >
                {startButtonLabel}
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={refreshing || busyAction !== null}
              onClick={() => void fetchCluster(false)}
            >
              {refreshing ? "刷新中…" : "刷新显卡"}
            </Button>
            <Button type="button" variant="secondary" size="sm" onClick={toggleLogs}>
              {showLogs ? "收起日志" : "查看日志"}
            </Button>
          </div>
        }
      />

      {error ? <ErrorState message={error} /> : null}
      {notice ? <p className="card-footer-note">{notice}</p> : null}

      {cluster ? (
        <p className="field-hint" style={{ marginTop: 6 }}>
          {cluster.idle_stop_minutes > 0 ? (
            active ? (
              (() => {
                const idleMin = Math.floor(cluster.idle_seconds / 60);
                const remainMin = Math.max(0, cluster.idle_stop_minutes - idleMin);
                return `空闲自动停机：无请求满 ${cluster.idle_stop_minutes} 分钟自动停止（当前已空闲 ${idleMin} 分钟，预计 ${remainMin} 分钟后自动释放显卡）。`;
              })()
            ) : (
              `空闲自动停机已开启：无请求满 ${cluster.idle_stop_minutes} 分钟将自动停止远端进程（可在下方转发配置调整）。`
            )
          ) : (
            "空闲自动停机已关闭（设为 0 分钟）；可在下方转发配置中重新开启。"
          )}
          {!active && cluster.last_auto_stop
            ? ` 上次于 ${formatDate(cluster.last_auto_stop.at)} 因空闲 ${cluster.last_auto_stop.idle_minutes} 分钟自动停止了 ${cluster.last_auto_stop.host}。`
            : ""}
        </p>
      ) : null}

      {targetLowVram ? (
        <label className="check-choice" style={{ marginTop: 8 }}>
          <input
            type="checkbox"
            checked={forceStart}
            disabled={busyAction !== null}
            onChange={event => setForceStart(event.currentTarget.checked)}
          />
          当前目标卡空闲显存 {formatGiB(targetFreeMib ?? 0)}（低于建议 {formatGiB(minNeedMib)}），勾选以强制启动
        </label>
      ) : null}

      {loading && !cluster ? (
        <p className="field-hint" style={{ marginTop: 10 }}>正在通过 SSH 巡检 ISLAB-32 与 ISLAB-33 显卡状态…</p>
      ) : null}

      {cluster ? (
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
            gap: 12,
            marginTop: 12,
          }}
        >
          {cluster.hosts.map(host => (
            <div
              key={host.alias}
              style={{
                padding: 12,
                borderRadius: 8,
                background: "var(--surface-2, rgba(255,255,255,0.03))",
                border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                display: "grid",
                gap: 8,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <div>
                  <strong style={{ fontSize: 14 }}>{host.alias}</strong>
                  <span className="field-hint" style={{ marginLeft: 8 }}>{host.ip}</span>
                </div>
                <Badge tone={!host.reachable ? "error" : host.running ? "success" : "neutral"}>
                  {!host.reachable ? "离线" : host.running ? "运行中" : "空闲"}
                </Badge>
              </div>

              {host.error ? (
                <div className="field-hint" style={{ color: "var(--status-error, #e5534b)" }}>{host.error}</div>
              ) : (
                <div style={{ display: "grid", gap: 6 }}>
                  {host.gpus.map(gpu => {
                    const isRunningGpu = host.processes.some(p => p.gpu_index === gpu.index);
                    const isRecommended = !active && recommended?.host === host.alias && recommended?.gpu_index === gpu.index;
                    const isSelected = !active && selected?.host === host.alias && selected?.gpuIndex === gpu.index;
                    const freeRatio = gpu.memory_total_mib > 0 ? Math.round((gpu.memory_free_mib / gpu.memory_total_mib) * 100) : 0;

                    return (
                      <button
                        key={gpu.index}
                        type="button"
                        disabled={Boolean(active) || busyAction !== null}
                        onClick={() => {
                          if (isSelected) {
                            setSelected(null);
                          } else {
                            setSelected({ host: host.alias, gpuIndex: gpu.index });
                          }
                        }}
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          padding: "7px 10px",
                          borderRadius: 6,
                          textAlign: "left",
                          cursor: active ? "default" : "pointer",
                          color: "inherit",
                          background: isSelected
                            ? "rgba(217, 119, 87, 0.16)"
                            : isRunningGpu
                              ? "rgba(74, 189, 134, 0.12)"
                              : "var(--surface-1, rgba(0,0,0,0.16))",
                          border: isSelected
                            ? "1px solid var(--accent, #d97757)"
                            : isRunningGpu
                              ? "1px solid var(--status-success, #4abd86)"
                              : "1px solid var(--border-subtle, rgba(255,255,255,0.06))",
                          fontSize: 12,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <span style={{ fontWeight: 600 }}>GPU {gpu.index}</span>
                          {isRunningGpu ? <Badge tone="success">当前</Badge> : null}
                          {!isRunningGpu && isSelected ? <Badge tone="warning">已选</Badge> : null}
                          {!isRunningGpu && !isSelected && isRecommended ? <Badge tone="neutral">推荐</Badge> : null}
                        </div>
                        <div className="field-hint" style={{ fontVariantNumeric: "tabular-nums" }}>
                          空闲 <strong style={{ color: gpu.enough_vram ? "var(--status-success, #4abd86)" : "inherit" }}>
                            {formatGiB(gpu.memory_free_mib)}
                          </strong> / {formatGiB(gpu.memory_total_mib)} ({freeRatio}%) · {gpu.utilization_pct}%
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ))}
        </div>
      ) : null}

      {showLogs ? (
        <div style={{ marginTop: 12, display: "grid", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="field-hint">远端启动日志（/home/han.li/run/llama-server.log 末尾 80 行）</span>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={logsLoading}
              onClick={() => void fetchLogs(cluster?.active?.host)}
            >
              {logsLoading ? "读取中…" : "刷新日志"}
            </Button>
          </div>
          <pre
            style={{
              margin: 0,
              padding: 10,
              borderRadius: 6,
              maxHeight: 280,
              overflow: "auto",
              background: "var(--surface-1, rgba(0,0,0,0.22))",
              border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
              fontSize: 12,
              lineHeight: 1.5,
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
            }}
          >
            {logsLoading && !logsText ? "正在读取日志…" : logsText}
          </pre>
        </div>
      ) : null}
    </Card>
  );
}
