"use client";

import "./jasna.css";
import { repairProgress, type RepairProgress } from "./jasna-progress";
import { JasnaSettings } from "./jasna-settings";
import { JasnaDownload } from "./jasna-download";
import { JasnaQueue, type Entry, useJasnaUploads, localOutput } from "./jasna-queue";
import { Icon } from "../ui/icon";
import type { GpuResponse } from "../../lib/types";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API_PATHS, ApiError, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { Badge, Button, Card, CardHeader, EmptyState, Field, LoadingState } from "../ui/primitives";
import {
  DEFAULT_JASNA_CONFIG,
  type JasnaConfig,
  type JasnaInfo,
  type JasnaProfile,
  type JasnaTaskSummary,
} from "./jasna-config";

function formatTime(ts?: number | null): string {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

function temporaryDisconnect(error: unknown) {
  return (
    error instanceof TypeError ||
    (error instanceof ApiError && (error.status >= 500 || [408, 429].includes(error.status)))
  );
}

function statusMeta(status: JasnaTaskSummary["status"]): {
  label: string;
  tone: "info" | "success" | "error" | "warning";
} {
  switch (status) {
    case "running":
      return { label: "运行中", tone: "info" };
    case "completed":
      return { label: "已完成", tone: "success" };
    case "stopped":
      return { label: "已停止", tone: "warning" };
    default:
      return { label: "失败", tone: "error" };
  }
}

function CheckboxField({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  return (
    <label className="jasna-check-field">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>
        <strong>{label}</strong>
        {hint ? <small>{hint}</small> : null}
      </span>
    </label>
  );
}

export function JasnaPanel() {
  const [info, setInfo] = useState<JasnaInfo | null>(null);
  const [profiles, setProfiles] = useState<JasnaProfile[]>([]);
  const [activeProfile, setActiveProfile] = useState<string>("LTX 默认");
  const [config, setConfig] = useState<JasnaConfig>(DEFAULT_JASNA_CONFIG);
  const [dirty, setDirty] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // 另存为 / 激活面板
  const [saveAsOpen, setSaveAsOpen] = useState(false);
  const [saveAsName, setSaveAsName] = useState("");
  const [activateOpen, setActivateOpen] = useState(false);
  const [licenseCode, setLicenseCode] = useState("");
  const [activateOnline, setActivateOnline] = useState(false);
  const [activating, setActivating] = useState(false);

  // 命令预览
  const [previewCmd, setPreviewCmd] = useState("");
  const [previewError, setPreviewError] = useState("");

  // 任务与日志
  const [tasks, setTasks] = useState<JasnaTaskSummary[]>([]);
  const [tracked, setTracked] = useState<RepairProgress>();
  const observeTask = useCallback((task: JasnaTaskSummary) => {
    setTracked((previous) => repairProgress(task, previous));
  }, []);
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [selectedTask, setSelectedTask] = useState<JasnaTaskSummary | null>(null);
  const [drawer, setDrawer] = useState<"history" | "tools" | null>(null);
  const [starting, setStarting] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);

  const importInputRef = useRef<HTMLInputElement | null>(null);
  const logBoxRef = useRef<HTMLPreElement | null>(null);

  const currentProfileObj = useMemo(
    () => profiles.find((p) => p.name === activeProfile) ?? null,
    [profiles, activeProfile],
  );

  const updateField = useCallback(<K extends keyof JasnaConfig>(key: K, value: JasnaConfig[K]) => {
    setConfig((prev) => ({ ...prev, [key]: value }));
    setDirty(true);
  }, []);

  const loadInitial = useCallback(async () => {
    try {
      const [profRes, tasksRes] = await Promise.all([
        apiFetch<{ active: string; profiles: JasnaProfile[] }>(`${API_PATHS.jasna}/profiles`),
        apiFetch<{ tasks: JasnaTaskSummary[] }>(`${API_PATHS.jasna}/tasks`),
      ]);

      setProfiles(profRes.profiles);
      const chosen = profRes.profiles.find((p) => p.name === profRes.active) ?? profRes.profiles[0];
      if (chosen) {
        setActiveProfile(chosen.name);
        setConfig({ ...DEFAULT_JASNA_CONFIG, ...chosen.config });
      }
      setTasks(tasksRes.tasks);
      if (tasksRes.tasks.length > 0) {
        setSelectedTaskId(tasksRes.tasks[0].id);
      }
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void apiFetch<JasnaInfo>(API_PATHS.jasna + "/info")
      .then(setInfo)
      .catch((err) => setError(errorMessage(err)));
    const timer = window.setTimeout(loadInitial, 0);
    return () => window.clearTimeout(timer);
  }, [loadInitial]);

  // 防抖刷新命令预览
  useEffect(() => {
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiFetch<{ command: string }>(`${API_PATHS.jasna}/preview-command`, {
          method: "POST",
          body: jsonBody({ config }),
        });
        setPreviewCmd(res.command);
        setPreviewError("");
      } catch (err) {
        setPreviewError(errorMessage(err));
      }
    }, 180);
    return () => window.clearTimeout(timer);
  }, [config]);

  // 轮询任务列表与选中任务日志
  const refreshTasks = useCallback(async () => {
    try {
      const res = await apiFetch<{ tasks: JasnaTaskSummary[] }>(`${API_PATHS.jasna}/tasks`);
      const active = res.tasks.find((t) => t.status === "running");
      // 新标签页没有上传队列，仍需从任务详情中找到外层进度，不能只看最后一行。
      const loadDetail = (id: string) => apiFetch<JasnaTaskSummary>(API_PATHS.jasna + "/tasks/" + id);
      const detail = active ? await loadDetail(active.id) : undefined;
      if (detail) observeTask(detail);
      else if (res.tasks[0]?.status === "completed") {
        const finished = res.tasks[0];
        setTracked((prev) => (prev?.taskId === finished.id ? repairProgress(finished) : prev));
      }
      setTasks(res.tasks.map((t) => (t.id === detail?.id ? detail : t)));
      setReconnecting(false);
      if (selectedTaskId && drawer === "history") {
        const selected = detail?.id === selectedTaskId ? detail : await loadDetail(selectedTaskId);
        setSelectedTask((prev) => (prev?.id === selected.id ? selected : prev));
      }
    } catch (err) {
      if (temporaryDisconnect(err)) setReconnecting(true);
    }
  }, [selectedTaskId, drawer, observeTask]);

  useEffect(() => {
    if (starting) return;
    const hasRunning = tasks.some((t) => t.status === "running");
    const intervalMs = hasRunning ? 1500 : 6000;
    const timer = window.setInterval(() => {
      void refreshTasks();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [tasks, refreshTasks, starting]);

  useEffect(() => {
    if (!selectedTaskId || drawer !== "history") {
      return;
    }
    const abort = new AbortController();
    void apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks/${selectedTaskId}`, { signal: abort.signal })
      .then(setSelectedTask)
      .catch(() => {});
    return () => abort.abort();
  }, [selectedTaskId, drawer]);

  useEffect(() => {
    if (logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
    }
  }, [selectedTask?.logs?.length]);

  async function selectProfile(name: string) {
    const target = profiles.find((p) => p.name === name);
    if (!target) return;
    setActiveProfile(name);
    setConfig({ ...DEFAULT_JASNA_CONFIG, ...target.config });
    setDirty(false);
    setNotice(`已加载配置文件「${name}」`);
    try {
      await apiFetch(`${API_PATHS.jasna}/profiles/active`, {
        method: "PUT",
        body: jsonBody({ name }),
      });
    } catch {
      // 忽略记录活跃配置失败
    }
  }

  async function saveCurrentProfile() {
    if (!activeProfile) return;
    if (currentProfileObj?.builtin) {
      setSaveAsName(`${activeProfile}（自定义）`);
      setSaveAsOpen(true);
      return;
    }
    try {
      const res = await apiFetch<{ active: string; profiles: JasnaProfile[] }>(`${API_PATHS.jasna}/profiles`, {
        method: "POST",
        body: jsonBody({ name: activeProfile, config, set_active: true }),
      });
      setProfiles(res.profiles);
      setActiveProfile(res.active);
      setDirty(false);
      setNotice(`已保存配置文件「${res.active}」`);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function confirmSaveAs() {
    const name = saveAsName.trim();
    if (!name) return;
    try {
      const res = await apiFetch<{ active: string; profiles: JasnaProfile[] }>(`${API_PATHS.jasna}/profiles`, {
        method: "POST",
        body: jsonBody({ name, config, set_active: true }),
      });
      setProfiles(res.profiles);
      setActiveProfile(res.active);
      setDirty(false);
      setSaveAsOpen(false);
      setSaveAsName("");
      setNotice(`已另存为配置文件「${res.active}」`);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function removeCurrentProfile() {
    if (!currentProfileObj || currentProfileObj.builtin) return;
    if (!window.confirm(`确定删除配置文件「${currentProfileObj.name}」吗？`)) return;
    try {
      const res = await apiFetch<{ active: string; profiles: JasnaProfile[] }>(
        `${API_PATHS.jasna}/profiles/${encodeURIComponent(currentProfileObj.name)}`,
        { method: "DELETE" },
      );
      setProfiles(res.profiles);
      const next = res.profiles.find((p) => p.name === res.active) ?? res.profiles[0];
      if (next) {
        setActiveProfile(next.name);
        setConfig({ ...DEFAULT_JASNA_CONFIG, ...next.config });
      }
      setDirty(false);
      setNotice(`已删除配置文件「${currentProfileObj.name}」`);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function exportProfileJson() {
    const payload = {
      name: activeProfile,
      exported_at: new Date().toISOString(),
      config,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `jasna-profile-${activeProfile.replace(/[^\w\u4e00-\u9fa5-]+/g, "_")}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setNotice("已导出 JSON 配置文件");
  }

  async function handleImportFile(file: File) {
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as { name?: string; config?: Partial<JasnaConfig> } & Partial<JasnaConfig>;
      const rawCfg = parsed.config && typeof parsed.config === "object" ? parsed.config : parsed;
      const merged = { ...DEFAULT_JASNA_CONFIG, ...rawCfg };
      setConfig(merged);
      setDirty(true);
      const suggested = (parsed.name || file.name.replace(/\.json$/i, "")).trim();
      if (suggested) {
        setSaveAsName(suggested);
        setSaveAsOpen(true);
      }
      setNotice("已载入 JSON 配置，可点击保存为配置文件");
      setError("");
    } catch (err) {
      setError(`导入配置失败：${errorMessage(err)}`);
    }
  }

  async function handleActivate() {
    if (!licenseCode.trim()) return;
    setActivating(true);
    try {
      const res = await apiFetch<{ ok: boolean; output: string }>(`${API_PATHS.jasna}/activate`, {
        method: "POST",
        body: jsonBody({ license_code: licenseCode.trim(), online: activateOnline }),
      });
      setNotice(res.output || (res.ok ? "激活成功" : "激活未完成"));
      setLicenseCode("");
      setActivateOpen(false);
      const refreshed = await apiFetch<JasnaInfo>(`${API_PATHS.jasna}/info`);
      setInfo(refreshed);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setActivating(false);
    }
  }

  async function handleStopTask(taskId: string) {
    try {
      const updated = await apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks/${taskId}/stop`, {
        method: "POST",
      });
      setSelectedTask((prev) => (prev?.id === taskId ? updated : prev));
      await refreshTasks();
      setNotice(`已发送停止信号给任务 ${taskId}`);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleDeleteTask(taskId: string) {
    try {
      await apiFetch(`${API_PATHS.jasna}/tasks/${taskId}`, { method: "DELETE" });
      setTasks((prev) => prev.filter((t) => t.id !== taskId));
      if (selectedTaskId === taskId) {
        setSelectedTaskId(null);
        setSelectedTask(null);
      }
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleCopyCommand() {
    if (!previewCmd) return;
    await copyToClipboard(previewCmd);
    setNotice("已复制 CLI 命令到剪贴板");
  }

  const detectionOptions = useMemo(() => {
    const base = new Set<string>([
      "rfdetr-v6",
      "rfdetr-vr-v1",
      "lada-yolo-v4",
      "rfdetr-v6-large",
      "zelefans-vr-yolo-v2",
      ...(info?.weights.detection_models || []),
    ]);
    return Array.from(base);
  }, [info]);

  const { entries, setEntries, current: queue, patchEntry } = useJasnaUploads(setError);

  const controller = useRef<AbortController | null>(null);
  const [gpu, setGpu] = useState("");
  const running = tasks.find((t) => t.status === "running");
  const pending = entries.filter((e) => e.status !== "completed");
  const done = entries.length - pending.length;
  const uploading = entries.find((e) => e.status === "uploading");
  const eligible = (entry: Entry) =>
    entry.status !== "completed" && (!!entry.input || !entry.status || entry.status === "uploading");
  const canStart =
    !!info?.exists &&
    !reconnecting &&
    !starting &&
    !running &&
    !!(entries.length ? pending.some(eligible) : config.input.trim()) &&
    !previewError;
  useEffect(
    () => () => {
      controller.current?.abort();
    },
    [],
  );
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(""), 3500);
    return () => clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    async function refresh() {
      const data = await apiFetch<GpuResponse>(API_PATHS.llama + "/gpus").catch(() => null);
      const g = data?.gpus?.[0];
      if (g)
        setGpu(
          `GPU ${g.gpu_util ?? "–"}%   VRAM ${g.total_mem ? Math.round((100 * (g.used_mem || 0)) / g.total_mem) : "–"}%`,
        );
    }
    void refresh();
    const timer = setInterval(refresh, 5000);
    return () => clearInterval(timer);
  }, []);
  async function start(imagesOnly = false) {
    if (!canStart) return;
    const isImage = (name: string) => /\.(png|webp|jpe?g|bmp|tiff?)$/i.test(name);
    if (imagesOnly && (entries.length ? pending.some((e) => !isImage(e.file.name)) : !isImage(config.input))) {
      setError("请仅添加图片，混合队列请使用底部开始按钮");
      return;
    }
    if (config.post_export_action === "shutdown" && !confirm("队列完成后将关闭服务器，确定继续？")) return;
    // 指定结束动作时，最后一个任务提交后就不能再改变本批次范围。
    const fixedBatch = config.post_export_action !== "none" ? new Set(pending.map((e) => e.file)) : null;
    const abort = new AbortController();
    controller.current = abort;
    setStarting(true);
    setError("");
    let current: Entry | undefined;
    const patch = (changes: Partial<Entry>) => {
      if (current) patchEntry(current.file, changes);
    };
    try {
      do {
        abort.signal.throwIfAborted();
        const next = { ...config };
        if (entries.length) {
          // 每轮读取最新列表，修复上一项时允许后续文件上传和入队。
          const waiting = queue.current.filter(
            (e) => eligible(e) && (!imagesOnly || isImage(e.file.name)) && (!fixedBatch || fixedBatch.has(e.file)),
          );
          if (!waiting.length) break;
          current = waiting.find((e) => e.input);
          if (!current?.input) {
            await new Promise((resolve) => setTimeout(resolve, 250));
            continue;
          }
          patch({ status: "running", task: undefined, repair: undefined, downloadable: false });
          next.input = current.input;
          next.output = localOutput(next.input, config);
          if (waiting.length > 1) {
            next.post_export_action = "none";
            next.post_export_command = "";
          }
        }
        let task = await apiFetch<JasnaTaskSummary>(API_PATHS.jasna + "/tasks", {
          method: "POST",
          body: jsonBody({ config: next, profile_name: activeProfile }),
        });
        setSelectedTaskId(task.id);
        setSelectedTask(task);
        let repair: RepairProgress | undefined;
        for (;;) {
          repair = repairProgress(task, repair);
          setTracked(repair);
          patch({ task: task.id, status: task.status, downloadable: task.downloadable, repair });
          const snapshot = task;
          setSelectedTask((prev) => (prev?.id === snapshot.id ? snapshot : prev));
          setTasks((prev) => [snapshot, ...prev.filter((t) => t.id !== snapshot.id)]);
          if (task.status !== "running") break;
          // Hub 重启期间只重试读取同一任务，保留当前进度和后续队列，不重复提交修复。
          for (;;) {
            await new Promise((resolve) => setTimeout(resolve, 1500));
            abort.signal.throwIfAborted();
            try {
              task = await apiFetch<JasnaTaskSummary>(API_PATHS.jasna + "/tasks/" + task.id, {
                signal: abort.signal,
              });
              setReconnecting(false);
              break;
            } catch (err) {
              if (!temporaryDisconnect(err)) throw err;
              setReconnecting(true);
            }
          }
        }
        if (task.status === "failed") throw new Error("处理失败，请查看日志");
        if (task.status === "stopped") break;
        current = undefined;
      } while (entries.length);
    } catch (err) {
      patch({ status: abort.signal.aborted ? "stopped" : "failed" });
      if (!abort.signal.aborted) setError(errorMessage(err));
    } finally {
      setStarting(false);
      setReconnecting(false);
      controller.current = null;
    }
  }
  const activeEntry = entries.find((e) => e.status === "running");
  const progress = activeEntry?.repair ?? (tracked && tracked.taskId === running?.id ? tracked : undefined);
  const finished = !running && !entries.length && tracked?.percent === 100 && tracked.taskId === tasks[0]?.id;
  const percent = running ? progress?.percent : finished || (done && !pending.length) ? 100 : undefined;
  function history(id?: string) {
    if (id) setSelectedTaskId(id);
    setDrawer("history");
  }
  if (loading) return <LoadingState label="正在检测本机 Jasna 环境与配置文件…" />;
  return (
    <div className="js-client">
      <JasnaQueue
        tasks={tasks}
        progress={progress}
        entries={entries}
        setEntries={setEntries}
        busy={starting}
        config={config}
        change={updateField}
        history={history}
        report={setError}
      />
      <section className="js-options">
        <div className="js-line js-toolbar">
          <label>预设{dirty ? " *" : ""}</label>
          <select aria-label="预设" value={activeProfile} onChange={(e) => void selectProfile(e.target.value)}>
            {profiles.map((p) => (
              <option key={p.name}>{p.name}</option>
            ))}
          </select>
          <button
            title="新建预设"
            onClick={() => {
              setSaveAsName("");
              setSaveAsOpen(!saveAsOpen);
            }}
          >
            <Icon name="plus" />
          </button>
          <button title="保存预设" onClick={() => void saveCurrentProfile()}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M4 4h13l3 3v13H4zM8 4v6h8V4M8 20v-6h8v6" />
            </svg>
          </button>
          <button
            title="删除预设"
            disabled={currentProfileObj?.builtin}
            onClick={() => void removeCurrentProfile()}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M4 6h16M9 3h6M7 6l1 14h8l1-14M11 9v8m2 0V9" />
            </svg>
          </button>
          <button title="恢复当前预设" onClick={() => void selectProfile(activeProfile)}>
            ↻
          </button>
          <button title="命令预览、预设导入导出与许可证" onClick={() => setDrawer("tools")}>
            ⋯
          </button>
        </div>
        {saveAsOpen ? (
          <div className="jasna-save-as">
            <input
              value={saveAsName}
              onChange={(e) => setSaveAsName(e.target.value)}
              placeholder="输入新配置文件名称，例如：我的 LTX 4K 偏好"
              onKeyDown={(e) => {
                if (e.key === "Enter") void confirmSaveAs();
              }}
            />
            <Button size="sm" disabled={!saveAsName.trim()} onClick={() => void confirmSaveAs()}>
              确认保存
            </Button>
            <Button variant="quiet" size="sm" onClick={() => setSaveAsOpen(false)}>
              取消
            </Button>
          </div>
        ) : null}
        <JasnaSettings
          config={config}
          change={updateField}
          detectors={detectionOptions}
          start={() => void start(true)}
          canStart={canStart}
        />
      </section>
      <footer className="js-status">
        {running ? (
          <button title="停止处理" onClick={() => void handleStopTask(running.id)}>
            ■
          </button>
        ) : starting ? (
          <button onClick={() => controller.current?.abort()}>暂停</button>
        ) : (
          <button title="开始处理" className="js-primary" disabled={!canStart} onClick={() => void start()}>
            ▶
          </button>
        )}
        <div className="js-progress">
          <span>
            {(reconnecting && "正在重新连接 Hub，等待同步任务状态…") ||
              running?.input ||
              (uploading
                ? "正在上传 " + uploading.file.name
                : starting
                  ? "正在准备文件…"
                  : !info
                    ? "正在检测 Jasna…"
                    : finished
                      ? "修复完成"
                      : pending.length
                        ? "等待处理"
                        : done
                          ? "队列已完成"
                          : "未在处理文件")}
          </span>
          <div className="js-line">
            {running && progress?.label && (
              <span className="js-phase" title="总进度按四个阶段等分，不代表剩余耗时">
                {progress.label}
              </span>
            )}
            <progress aria-label="当前文件修复进度" max="100" value={running ? percent : (percent ?? 0)} />
            {percent !== undefined ? (progress?.stage ? "约 " : "") + percent + "%" : running ? "…" : "—"}
          </div>
        </div>
        <small>
          FPS　{progress?.fps ?? "--"}
          <br />
          {progress?.stage ? "本阶段剩余" : "ETA"}　{progress?.eta ?? "--"}
        </small>
        {gpu && <small className="js-gpu">{gpu}</small>}
        <small>
          队列
          <br />
          {done} / {entries.length || (running ? 1 : 0)}
        </small>
        <button onClick={() => history()}>﹥ 日志</button>
      </footer>
      {drawer && (
        <div className="js-mask" onClick={() => setDrawer(null)}>
          <section className="js-drawer" onClick={(e) => e.stopPropagation()}>
            <div className="js-line">
              <strong>{drawer === "tools" ? "Jasna 工具" : "历史与日志"}</strong>
              <button onClick={() => setDrawer(null)}>关闭</button>
            </div>
            {drawer === "tools" ? (
              <>
                <div className="js-line">
                  <button onClick={() => importInputRef.current?.click()}>导入 JSON</button>
                  <button onClick={exportProfileJson}>导出 JSON</button>
                  <button onClick={() => setActivateOpen(!activateOpen)}>
                    许可证管理 · {info?.activated ? "已激活" : "未激活"}
                  </button>
                  <input
                    hidden
                    ref={importInputRef}
                    type="file"
                    accept=".json"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) {
                        void handleImportFile(f);
                        setDrawer(null);
                      }
                    }}
                  />
                </div>
                {activateOpen ? (
                  <Card className="jasna-inline-card">
                    <CardHeader
                      title="许可证激活与状态"
                      description={
                        info?.activation_output ||
                        "可输入支持者许可证码进行激活（容器或无 TPM 权限时自动在线核验）。"
                      }
                      actions={
                        <Button variant="quiet" size="sm" onClick={() => setActivateOpen(false)}>
                          收起
                        </Button>
                      }
                    />
                    <div className="form-grid">
                      <Field label="许可证码（--license-code）" className="field-wide">
                        <input
                          value={licenseCode}
                          onChange={(e) => setLicenseCode(e.target.value)}
                          placeholder="例如：JL1-..."
                        />
                      </Field>
                      <CheckboxField
                        label="强制在线模式（--online）"
                        hint="不占用离线设备名额，适合共享/临时机器"
                        checked={activateOnline}
                        onChange={setActivateOnline}
                      />
                      <div className="form-actions">
                        <Button
                          size="sm"
                          disabled={activating || !licenseCode.trim()}
                          onClick={() => void handleActivate()}
                        >
                          {activating ? "激活中…" : "立即激活"}
                        </Button>
                      </div>
                    </div>
                  </Card>
                ) : null}
                <div className="js-line">
                  CLI 参数预览<button onClick={() => void handleCopyCommand()}>复制命令</button>
                </div>
                {entries.length > 0 && <p>本地文件路径将在上传后生成，实际命令可在历史中查看。</p>}
                <pre className="jasna-cmd-box">{previewError || previewCmd}</pre>
              </>
            ) : (
              <>
                <Card>
                  <CardHeader
                    eyebrow="后台任务"
                    title={`运行记录（${tasks.length}）`}
                    actions={
                      <Button variant="quiet" size="sm" onClick={() => void refreshTasks()}>
                        刷新
                      </Button>
                    }
                  />
                  {tasks.length === 0 ? (
                    <EmptyState title="暂无执行记录" detail="添加文件后点击开始，即可在后台运行并查看实时日志。" />
                  ) : (
                    <div className="jasna-task-list">
                      {tasks.map((task) => {
                        const meta = statusMeta(task.status);
                        const active = task.id === selectedTaskId;
                        return (
                          <div
                            key={task.id}
                            className={`jasna-task-item${active ? " is-active" : ""}`}
                            onClick={() => setSelectedTaskId(task.id)}
                          >
                            <div className="jasna-task-head">
                              <strong>{task.model}</strong>
                              <Badge tone={meta.tone}>{meta.label}</Badge>
                            </div>
                            <div className="jasna-task-meta">
                              <span title={task.input}>{task.input || "(未填输入)"}</span>
                              <span>{formatTime(task.created_at)}</span>
                            </div>
                            <div className="jasna-task-actions" onClick={(e) => e.stopPropagation()}>
                              {task.downloadable && (
                                <JasnaDownload id={task.id} filename={task.output || task.input} />
                              )}
                              {task.status === "running" ? (
                                <Button variant="danger" size="sm" onClick={() => void handleStopTask(task.id)}>
                                  停止
                                </Button>
                              ) : (
                                <Button variant="quiet" size="sm" onClick={() => void handleDeleteTask(task.id)}>
                                  移除
                                </Button>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {selectedTask ? (
                    <div className="jasna-log-wrap">
                      <pre className="jasna-cmd-box">{selectedTask.command}</pre>
                      <div className="jasna-log-head">
                        <span>任务日志 · {selectedTask.id}</span>
                        <span>退出码：{selectedTask.returncode ?? "-"}</span>
                      </div>
                      <pre className="jasna-log-box" ref={logBoxRef}>
                        {selectedTask.logs && selectedTask.logs.length > 0
                          ? selectedTask.logs.join("\n")
                          : "等待输出日志…"}
                      </pre>
                    </div>
                  ) : null}
                </Card>
              </>
            )}
          </section>
        </div>
      )}
      {(error || previewError || notice || info?.exists === false) && (
        <div className="js-toast" role="status">
          {error || previewError || (info?.exists === false ? "未找到 Jasna 可执行文件" : notice)}
          <button
            title="关闭提示"
            onClick={() => {
              setError("");
              setNotice("");
            }}
          >
            ×
          </button>
        </div>
      )}
    </div>
  );
}
