"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { Badge, Button, Card, CardHeader, EmptyState, ErrorState, Field, LoadingState, PageHeader } from "../ui/primitives";
import {
  CODEC_OPTIONS,
  DEFAULT_JASNA_CONFIG,
  DEINTERLACE_OPTIONS,
  DENOISE_OPTIONS,
  DLSS5_PRESET_OPTIONS,
  DLSS5_STYLE_OPTIONS,
  FRAME_GEN_OPTIONS,
  LOG_LEVEL_OPTIONS,
  LTX_OVERLAP_OPTIONS,
  LTX_VAE_OPTIONS,
  POST_EXPORT_OPTIONS,
  RESTORATION_MODEL_OPTIONS,
  RETARGET_FPS_OPTIONS,
  RTX_QUALITY_OPTIONS,
  RTX_STRENGTH_OPTIONS,
  SECONDARY_OPTIONS,
  UPSCALE_OPTIONS,
  VIDEO_ENCODER_OPTIONS,
  VR_MODE_OPTIONS,
  type JasnaConfig,
  type JasnaInfo,
  type JasnaProfile,
  type JasnaTaskSummary,
} from "./jasna-config";

type SectionTab = "all" | "core" | "enhance" | "detection" | "encoding" | "image" | "advanced";

const SECTION_TABS: { id: SectionTab; label: string }[] = [
  { id: "core", label: "核心与 LTX" },
  { id: "enhance", label: "二次修复与超分" },
  { id: "detection", label: "检测与 VR" },
  { id: "encoding", label: "编码与画质" },
  { id: "image", label: "图片修复 (SD1.5)" },
  { id: "advanced", label: "硬件 / 流 / 动作" },
  { id: "all", label: "展开全部" },
];

function formatTime(ts?: number | null): string {
  if (!ts) return "-";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

function statusMeta(status: JasnaTaskSummary["status"]): { label: string; tone: "info" | "success" | "error" | "warning" } {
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
      <input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)} />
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

  const [sectionTab, setSectionTab] = useState<SectionTab>("core");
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
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);
  const [selectedTask, setSelectedTask] = useState<JasnaTaskSummary | null>(null);
  const [starting, setStarting] = useState(false);

  const importInputRef = useRef<HTMLInputElement | null>(null);
  const logBoxRef = useRef<HTMLPreElement | null>(null);

  const currentProfileObj = useMemo(
    () => profiles.find(p => p.name === activeProfile) ?? null,
    [profiles, activeProfile],
  );

  const isLtx = config.restoration_model_name.startsWith("ltx");
  const isBasic = config.restoration_model_name === "basicvsrpp";

  const showSection = (id: Exclude<SectionTab, "all">) => sectionTab === "all" || sectionTab === id;

  const updateField = useCallback(<K extends keyof JasnaConfig>(key: K, value: JasnaConfig[K]) => {
    setConfig(prev => ({ ...prev, [key]: value }));
    setDirty(true);
  }, []);

  const loadInitial = useCallback(async () => {
    try {
      const [infoRes, profRes, tasksRes] = await Promise.all([
        apiFetch<JasnaInfo>(`${API_PATHS.jasna}/info`),
        apiFetch<{ active: string; profiles: JasnaProfile[] }>(`${API_PATHS.jasna}/profiles`),
        apiFetch<{ tasks: JasnaTaskSummary[] }>(`${API_PATHS.jasna}/tasks`),
      ]);
      setInfo(infoRes);
      setProfiles(profRes.profiles);
      const chosen = profRes.profiles.find(p => p.name === profRes.active) ?? profRes.profiles[0];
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
    void loadInitial();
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
      setTasks(res.tasks);
      if (selectedTaskId) {
        const detail = await apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks/${selectedTaskId}`);
        setSelectedTask(detail);
      }
    } catch {
      // 忽略瞬时轮询错误
    }
  }, [selectedTaskId]);

  useEffect(() => {
    const hasRunning = tasks.some(t => t.status === "running");
    const intervalMs = hasRunning ? 1500 : 6000;
    const timer = window.setInterval(() => {
      void refreshTasks();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [tasks, refreshTasks]);

  useEffect(() => {
    if (!selectedTaskId) {
      setSelectedTask(null);
      return;
    }
    void apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks/${selectedTaskId}`)
      .then(setSelectedTask)
      .catch(() => {});
  }, [selectedTaskId]);

  useEffect(() => {
    if (logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight;
    }
  }, [selectedTask?.logs?.length]);

  async function selectProfile(name: string) {
    const target = profiles.find(p => p.name === name);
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
      const next = res.profiles.find(p => p.name === res.active) ?? res.profiles[0];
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

  async function handleStartTask() {
    if (!config.input.trim()) {
      setError("请先填写输入视频、图片或文件夹路径（--input）");
      return;
    }
    setStarting(true);
    try {
      const created = await apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks`, {
        method: "POST",
        body: jsonBody({ config, profile_name: activeProfile }),
      });
      setSelectedTaskId(created.id);
      setSelectedTask(created);
      setTasks(prev => [created, ...prev.filter(t => t.id !== created.id)]);
      setNotice(`任务 ${created.id} 已启动`);
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setStarting(false);
    }
  }

  async function handleStopTask(taskId: string) {
    try {
      const updated = await apiFetch<JasnaTaskSummary>(`${API_PATHS.jasna}/tasks/${taskId}/stop`, { method: "POST" });
      setSelectedTask(prev => (prev?.id === taskId ? updated : prev));
      await refreshTasks();
      setNotice(`已发送停止信号给任务 ${taskId}`);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function handleDeleteTask(taskId: string) {
    try {
      await apiFetch(`${API_PATHS.jasna}/tasks/${taskId}`, { method: "DELETE" });
      setTasks(prev => prev.filter(t => t.id !== taskId));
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

  return (
    <div className="jasna-page">
      <PageHeader
        kicker="模型管理"
        title="Jasna 视频修复"
        description="基于本机 Jasna CLI 的可视化参数控制台，支持 LTX / BasicVSR++ 全部参数、配置文件预设与后台任务日志。"
        actions={
          <div className="jasna-header-actions">
            {info ? (
              <Badge tone={info.activated ? "success" : "warning"}>
                {info.activated ? `已激活${info.version ? ` · v${info.version}` : ""}` : "未激活"}
              </Badge>
            ) : null}
            <Button variant="secondary" size="sm" onClick={() => setActivateOpen(v => !v)}>
              许可证管理
            </Button>
            <Button size="sm" disabled={starting || !info?.exists} onClick={() => void handleStartTask()}>
              {starting ? "正在启动…" : "开始执行"}
            </Button>
          </div>
        }
      />

      {error ? <ErrorState message={error} /> : null}
      {notice ? (
        <div className="inline-message">
          <Badge tone="info">提示</Badge>
          <span>{notice}</span>
        </div>
      ) : null}

      {activateOpen ? (
        <Card className="jasna-inline-card">
          <CardHeader
            title="许可证激活与状态"
            description={info?.activation_output || "可输入支持者许可证码进行激活（容器或无 TPM 权限时自动在线核验）。"}
            actions={<Button variant="quiet" size="sm" onClick={() => setActivateOpen(false)}>收起</Button>}
          />
          <div className="form-grid">
            <Field label="许可证码（--license-code）" className="field-wide">
              <input
                value={licenseCode}
                onChange={e => setLicenseCode(e.target.value)}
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
              <Button size="sm" disabled={activating || !licenseCode.trim()} onClick={() => void handleActivate()}>
                {activating ? "激活中…" : "立即激活"}
              </Button>
            </div>
          </div>
        </Card>
      ) : null}

      {loading ? <LoadingState label="正在检测本机 Jasna 环境与配置文件…" /> : (
        <>
          {/* 配置文件 / 预设工具栏 */}
          <Card className="jasna-profile-bar">
            <div className="jasna-profile-row">
              <div className="jasna-profile-select">
                <span className="field-label">配置文件（预设）</span>
                <div className="jasna-profile-select-line">
                  <select value={activeProfile} onChange={e => void selectProfile(e.target.value)}>
                    {profiles.map(p => (
                      <option key={p.name} value={p.name}>
                        {p.name}{p.builtin ? "（内置）" : ""}
                      </option>
                    ))}
                  </select>
                  {dirty ? <Badge tone="warning">未保存修改</Badge> : <Badge tone="neutral">已同步</Badge>}
                </div>
              </div>
              <div className="jasna-profile-buttons">
                <Button size="sm" onClick={() => void saveCurrentProfile()}>
                  {currentProfileObj?.builtin ? "另存为配置" : "保存当前配置"}
                </Button>
                <Button variant="secondary" size="sm" onClick={() => { setSaveAsName(""); setSaveAsOpen(v => !v); }}>
                  另存为…
                </Button>
                {!currentProfileObj?.builtin ? (
                  <Button variant="danger" size="sm" onClick={() => void removeCurrentProfile()}>删除</Button>
                ) : null}
                <Button variant="quiet" size="sm" onClick={() => importInputRef.current?.click()}>导入 JSON</Button>
                <Button variant="quiet" size="sm" onClick={exportProfileJson}>导出 JSON</Button>
                <Button
                  variant="quiet"
                  size="sm"
                  onClick={() => {
                    setConfig({ ...DEFAULT_JASNA_CONFIG, input: config.input, output: config.output });
                    setDirty(true);
                    setNotice("已重置为 LTX 默认参数（保留输入/输出路径）");
                  }}
                >
                  恢复默认
                </Button>
                <input
                  ref={importInputRef}
                  type="file"
                  accept="application/json,.json"
                  style={{ display: "none" }}
                  onChange={e => {
                    const f = e.target.files?.[0];
                    if (f) void handleImportFile(f);
                    e.target.value = "";
                  }}
                />
              </div>
            </div>

            {saveAsOpen ? (
              <div className="jasna-save-as">
                <input
                  value={saveAsName}
                  onChange={e => setSaveAsName(e.target.value)}
                  placeholder="输入新配置文件名称，例如：我的 LTX 4K 偏好"
                  onKeyDown={e => { if (e.key === "Enter") void confirmSaveAs(); }}
                />
                <Button size="sm" disabled={!saveAsName.trim()} onClick={() => void confirmSaveAs()}>确认保存</Button>
                <Button variant="quiet" size="sm" onClick={() => setSaveAsOpen(false)}>取消</Button>
              </div>
            ) : null}
          </Card>

          {/* 分组切换标签 */}
          <div className="jasna-tabs" role="tablist">
            {SECTION_TABS.map(tab => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={sectionTab === tab.id}
                className={`jasna-tab${sectionTab === tab.id ? " is-active" : ""}`}
                onClick={() => setSectionTab(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="jasna-layout">
            <div className="jasna-main-col">
              {/* 1. 输入与输出（核心） */}
              {showSection("core") ? (
                <Card>
                  <CardHeader
                    eyebrow="输入 / 输出"
                    title="文件与导出范围"
                    description="支持单个视频、图片或整个文件夹；路径支持 ~ 展开。"
                  />
                  <div className="form-grid">
                    <Field label="输入路径（--input）" hint="视频文件、图片或文件夹路径" className="field-wide">
                      <input
                        value={config.input}
                        onChange={e => updateField("input", e.target.value)}
                        placeholder="例如：~/Videos/demo.mp4 或 ~/Videos/batch_dir"
                      />
                    </Field>
                    <Field label="输出路径（--output）" hint="留空则按默认规则生成；文件夹输入时填输出目录；填 - 输出 Y4M 到 stdout" className="field-wide">
                      <input
                        value={config.output}
                        onChange={e => updateField("output", e.target.value)}
                        placeholder="例如：~/Videos/demo_out.mp4（留空使用默认）"
                        disabled={config.stream}
                      />
                    </Field>
                    <Field label="批量文件名模板（--output-pattern）" hint="文件夹输入时生效，{original} 为原文件名">
                      <input
                        value={config.output_pattern}
                        onChange={e => updateField("output_pattern", e.target.value)}
                        placeholder="{original}_out"
                      />
                    </Field>
                    <Field label="仅修复指定片段（--segments）" hint="例如 10-25,01:10-01:30 或填 auto 自动扫描有码片段">
                      <input
                        value={config.segments}
                        onChange={e => updateField("segments", e.target.value)}
                        placeholder="留空处理整部视频，或填 auto"
                      />
                    </Field>
                    <Field label="临时工作目录（--working-directory）" hint="拼接分段时的临时目录，留空默认使用输出目录">
                      <input
                        value={config.working_directory}
                        onChange={e => updateField("working_directory", e.target.value)}
                        placeholder="留空默认"
                      />
                    </Field>
                    <Field label="仅扫描输出 JSON（--scan-output）" hint="填写后只检测马赛克位置并写 JSON，不执行修复">
                      <input
                        value={config.scan_output}
                        onChange={e => updateField("scan_output", e.target.value)}
                        placeholder="留空正常修复"
                      />
                    </Field>
                    {config.scan_output.trim() ? (
                      <Field label="扫描间隔秒数（--scan-interval）" hint="默认 1，填 0.25 更精细，填 0 逐帧扫描">
                        <input
                          type="number"
                          min="0"
                          step="0.25"
                          value={config.scan_interval}
                          onChange={e => updateField("scan_interval", Number(e.target.value))}
                        />
                      </Field>
                    ) : null}
                    <CheckboxField
                      label="分段 MP4 输出（--fmp4）"
                      hint="边处理边播放，意外中断后文件仍可播放（不可与 --segments / --stream 同用）"
                      checked={config.fmp4}
                      onChange={v => updateField("fmp4", v)}
                    />
                  </div>
                </Card>
              ) : null}

              {/* 2. 修复模型与 LTX 参数 */}
              {showSection("core") ? (
                <Card>
                  <CardHeader
                    eyebrow="视频修复"
                    title="修复模型与 LTX 参数"
                    description={info?.weights.ltx_installed ? "已检测到本地 ltx-restore 模型目录。" : "如缺少所选 LTX 权重，运行时 Jasna 会提示下载。"}
                  />
                  <div className="form-grid">
                    <Field label="修复模型（--restoration-model-name）" className="field-wide">
                      <select
                        value={config.restoration_model_name}
                        onChange={e => updateField("restoration_model_name", e.target.value)}
                      >
                        {RESTORATION_MODEL_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}{opt.hint ? ` — ${opt.hint}` : ""}
                          </option>
                        ))}
                      </select>
                    </Field>

                    <Field label="自定义模型路径（--restoration-model-path）" hint="留空默认读取 model_weights/ 下对应模型" className="field-wide">
                      <input
                        value={config.restoration_model_path}
                        onChange={e => updateField("restoration_model_path", e.target.value)}
                        placeholder="留空使用默认权重目录"
                      />
                    </Field>

                    {isLtx ? (
                      <>
                        <Field label="LTX 分块重叠帧数（--ltx-overlap）" hint="越少越快；33 为旧版高重叠模式">
                          <select
                            value={config.ltx_overlap}
                            onChange={e => updateField("ltx_overlap", Number(e.target.value))}
                          >
                            {LTX_OVERLAP_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                            ))}
                          </select>
                        </Field>
                        <Field label="自动分流阈值 %（--ltx-auto-split）" hint="小于画面高度该百分比的小马赛克交由 BasicVSR++ 加速；0 表示全部用 LTX">
                          <input
                            type="number"
                            min="0"
                            max="100"
                            value={config.ltx_auto_split}
                            onChange={e => updateField("ltx_auto_split", Number(e.target.value))}
                          />
                        </Field>
                        <Field label="LTX VAE 编码器（--ltx-vae-encoder）" hint="读取画面精度：full 最清晰，max 最快">
                          <select
                            value={config.ltx_vae_encoder}
                            onChange={e => updateField("ltx_vae_encoder", e.target.value)}
                          >
                            {LTX_VAE_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                            ))}
                          </select>
                        </Field>
                        <Field label="LTX VAE 解码器（--ltx-vae-decoder）" hint="还原画面精度：full 最清晰，max 最快">
                          <select
                            value={config.ltx_vae_decoder}
                            onChange={e => updateField("ltx_vae_decoder", e.target.value)}
                          >
                            {LTX_VAE_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                            ))}
                          </select>
                        </Field>
                        <Field label="LTX 随机种子（--ltx-seed）" hint="默认 20260923，不同种子生成细节略有差异">
                          <input
                            type="number"
                            value={config.ltx_seed}
                            onChange={e => updateField("ltx_seed", Number(e.target.value))}
                          />
                        </Field>
                        <Field label="小马赛克降噪（--denoise）" hint="LTX 下仅作用于 --ltx-auto-split 分流的小区域">
                          <select value={config.denoise} onChange={e => updateField("denoise", e.target.value)}>
                            {DENOISE_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                            ))}
                          </select>
                        </Field>
                        <CheckboxField
                          label="大画布 768px 模式（--ltx-large-canvas）"
                          hint="大面积马赛克由 512px 升至 768px 细节更好，但耗时最高 3 倍（需 ≥9GB 可用显存）"
                          checked={config.ltx_large_canvas}
                          onChange={v => updateField("ltx_large_canvas", v)}
                        />
                        <CheckboxField
                          label="LTX Fast 模式（--ltx-fast）"
                          hint="仅 RTX 50 系（Blackwell）且需 fast 模型文件，提速但略损细节"
                          checked={config.ltx_fast}
                          onChange={v => updateField("ltx_fast", v)}
                        />
                        <CheckboxField
                          label="LTX 试跑测速（--ltx-trial）"
                          hint="不加载模型权重仅测试速度，输出画面不做真实修复"
                          checked={config.ltx_trial}
                          onChange={v => updateField("ltx_trial", v)}
                        />
                      </>
                    ) : null}

                    {isBasic ? (
                      <>
                        <Field label="单次处理帧数（--max-clip-size）" hint="越大越稳越快但更吃显存，默认 90">
                          <input
                            type="number"
                            min="4"
                            max="2000"
                            value={config.max_clip_size}
                            onChange={e => updateField("max_clip_size", Number(e.target.value))}
                          />
                        </Field>
                        <Field label="相邻片段重叠帧数（--temporal-overlap）" hint="减少接缝闪烁，建议 8-20，默认 8">
                          <input
                            type="number"
                            min="0"
                            max="500"
                            value={config.temporal_overlap}
                            onChange={e => updateField("temporal_overlap", Number(e.target.value))}
                          />
                        </Field>
                        <Field label="空间降噪强度（--denoise）" hint="减少修复区域噪点伪影">
                          <select value={config.denoise} onChange={e => updateField("denoise", e.target.value)}>
                            {DENOISE_OPTIONS.map(opt => (
                              <option key={opt.value} value={opt.value}>{opt.label}</option>
                            ))}
                          </select>
                        </Field>
                        <CheckboxField
                          label="编译优化 BasicVSR++（--compile-basicvsrpp）"
                          hint="NVIDIA 提速约 3 倍，首次需编译 15-60 分钟（默认开启）"
                          checked={config.compile_basicvsrpp}
                          onChange={v => updateField("compile_basicvsrpp", v)}
                        />
                      </>
                    ) : null}
                  </div>
                </Card>
              ) : null}

              {/* 3. 二次修复与全画面超分 */}
              {showSection("enhance") ? (
                <>
                  <Card>
                    <CardHeader
                      eyebrow="二次修复"
                      title="修复区域锐化增强（--secondary-restoration）"
                      description="LTX 模型仅支持配合 RTX Super Res；UNet 4x 与 TVAI 仅用于 BasicVSR++。"
                    />
                    <div className="form-grid">
                      <Field label="二次修复方式" className="field-wide">
                        <select
                          value={config.secondary_restoration}
                          onChange={e => updateField("secondary_restoration", e.target.value)}
                        >
                          {SECONDARY_OPTIONS.map(opt => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                          ))}
                        </select>
                      </Field>

                      {config.secondary_restoration === "rtx-super-res" ? (
                        <>
                          <Field label="RTX 放大倍率（--rtx-scale）" hint="BasicVSR++ 可选 2 或 4；LTX 固定 2x">
                            <select
                              value={config.rtx_scale}
                              disabled={isLtx}
                              onChange={e => updateField("rtx_scale", Number(e.target.value))}
                            >
                              <option value={2}>2x</option>
                              <option value={4}>4x（BasicVSR++ 默认）</option>
                            </select>
                          </Field>
                          <Field label="RTX 质量（--rtx-quality）">
                            <select value={config.rtx_quality} onChange={e => updateField("rtx_quality", e.target.value)}>
                              {RTX_QUALITY_OPTIONS.map(opt => (
                                <option key={opt.value} value={opt.value}>{opt.label}</option>
                              ))}
                            </select>
                          </Field>
                          <Field label="RTX 降噪（--rtx-denoise）">
                            <select value={config.rtx_denoise} onChange={e => updateField("rtx_denoise", e.target.value)}>
                              {RTX_STRENGTH_OPTIONS.map(opt => (
                                <option key={opt.value} value={opt.value}>{opt.label}</option>
                              ))}
                            </select>
                          </Field>
                          <Field label="RTX 去模糊（--rtx-deblur）">
                            <select value={config.rtx_deblur} onChange={e => updateField("rtx_deblur", e.target.value)}>
                              {RTX_STRENGTH_OPTIONS.map(opt => (
                                <option key={opt.value} value={opt.value}>{opt.label}</option>
                              ))}
                            </select>
                          </Field>
                        </>
                      ) : null}

                      {config.secondary_restoration === "tvai" ? (
                        <>
                          <Field label="Topaz 模型（--tvai-model）" hint="如 iris-2、prob-4、iris-3">
                            <input value={config.tvai_model} onChange={e => updateField("tvai_model", e.target.value)} />
                          </Field>
                          <Field label="Topaz 放大倍率（--tvai-scale）">
                            <select value={config.tvai_scale} onChange={e => updateField("tvai_scale", Number(e.target.value))}>
                              <option value={1}>1x</option>
                              <option value={2}>2x</option>
                              <option value={4}>4x（默认）</option>
                            </select>
                          </Field>
                          <Field label="并行 Worker 数（--tvai-workers）">
                            <input
                              type="number"
                              min="1"
                              max="16"
                              value={config.tvai_workers}
                              onChange={e => updateField("tvai_workers", Number(e.target.value))}
                            />
                          </Field>
                          <Field label="Topaz ffmpeg 路径（--tvai-ffmpeg-path）">
                            <input
                              value={config.tvai_ffmpeg_path}
                              onChange={e => updateField("tvai_ffmpeg_path", e.target.value)}
                              placeholder="Windows 路径，留空使用默认"
                            />
                          </Field>
                          <Field label="高级参数（--tvai-args）" className="field-wide">
                            <input
                              value={config.tvai_args}
                              onChange={e => updateField("tvai_args", e.target.value)}
                              placeholder="留空使用默认滤镜参数"
                            />
                          </Field>
                          <CheckboxField
                            label="Topaz 前置降噪（--tvai-denoise）"
                            checked={config.tvai_denoise}
                            onChange={v => updateField("tvai_denoise", v)}
                          />
                        </>
                      ) : null}
                    </div>
                  </Card>

                  <Card>
                    <CardHeader
                      eyebrow="全画面超分"
                      title="整段视频放大（--upscale）"
                      description="在保存前放大整帧画面；不可与 --segments 或 --stream 同时使用。"
                    />
                    <div className="form-grid">
                      <Field label="超分算法（--upscale）" className="field-wide">
                        <select value={config.upscale} onChange={e => updateField("upscale", e.target.value)}>
                          {UPSCALE_OPTIONS.map(opt => (
                            <option key={opt.value} value={opt.value}>{opt.label}</option>
                          ))}
                        </select>
                      </Field>

                      {config.upscale !== "none" ? (
                        <>
                          <Field label="目标高度像素（--upscale-height）" hint="480~4320 的偶数，默认 2160（4K）">
                            <input
                              type="number"
                              min="480"
                              max="4320"
                              step="2"
                              value={config.upscale_height}
                              onChange={e => updateField("upscale_height", Number(e.target.value))}
                            />
                          </Field>
                          <Field label="AI 超分混合强度（--upscale-strength）" hint="0~1，默认 1.0；调低可混入普通缩放更自然">
                            <input
                              type="number"
                              min="0"
                              max="1"
                              step="0.05"
                              value={config.upscale_strength}
                              onChange={e => updateField("upscale_strength", Number(e.target.value))}
                            />
                          </Field>

                          {config.upscale === "rtx-super-res" ? (
                            <>
                              <Field label="RTX 超分质量（--upscale-rtx-quality）">
                                <select value={config.upscale_rtx_quality} onChange={e => updateField("upscale_rtx_quality", e.target.value)}>
                                  {RTX_QUALITY_OPTIONS.map(opt => (
                                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                                  ))}
                                </select>
                              </Field>
                              <Field label="RTX 超分降噪（--upscale-rtx-denoise）">
                                <select value={config.upscale_rtx_denoise} onChange={e => updateField("upscale_rtx_denoise", e.target.value)}>
                                  {RTX_STRENGTH_OPTIONS.map(opt => (
                                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                                  ))}
                                </select>
                              </Field>
                              <Field label="RTX 超分去模糊（--upscale-rtx-deblur）">
                                <select value={config.upscale_rtx_deblur} onChange={e => updateField("upscale_rtx_deblur", e.target.value)}>
                                  {RTX_STRENGTH_OPTIONS.map(opt => (
                                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                                  ))}
                                </select>
                              </Field>
                            </>
                          ) : null}

                          {config.upscale === "dlss5" ? (
                            <>
                              <Field label="DLSS 5 预设（--upscale-dlss5-preset）">
                                <select value={config.upscale_dlss5_preset} onChange={e => updateField("upscale_dlss5_preset", e.target.value)}>
                                  {DLSS5_PRESET_OPTIONS.map(opt => (
                                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                                  ))}
                                </select>
                              </Field>
                              <Field label="DLSS 5 风格（--upscale-dlss5-style）">
                                <select value={config.upscale_dlss5_style} onChange={e => updateField("upscale_dlss5_style", e.target.value)}>
                                  {DLSS5_STYLE_OPTIONS.map(opt => (
                                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                                  ))}
                                </select>
                              </Field>
                              <Field label="DLSS 5 强度（--upscale-dlss5-intensity）" hint="0~2，默认 1.0">
                                <input
                                  type="number"
                                  min="0"
                                  max="2"
                                  step="0.1"
                                  value={config.upscale_dlss5_intensity}
                                  onChange={e => updateField("upscale_dlss5_intensity", Number(e.target.value))}
                                />
                              </Field>
                            </>
                          ) : null}
                        </>
                      ) : null}
                    </div>
                  </Card>
                </>
              ) : null}

              {/* 4. 检测与 VR */}
              {showSection("detection") ? (
                <Card>
                  <CardHeader
                    eyebrow="检测与 VR"
                    title="马赛克检测与 VR 投影"
                    description="默认使用 rfdetr-v6（快速）；VR180 可自动识别或手动指定投影格式。"
                  />
                  <div className="form-grid">
                    <Field label="检测模型（--detection-model）">
                      <select
                        value={config.detection_model}
                        onChange={e => updateField("detection_model", e.target.value)}
                      >
                        {detectionOptions.map(m => (
                          <option key={m} value={m}>{m}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="自定义检测权重路径（--detection-model-path）">
                      <input
                        value={config.detection_model_path}
                        onChange={e => updateField("detection_model_path", e.target.value)}
                        placeholder="留空自动从 model_weights/ 读取"
                      />
                    </Field>
                    <Field label="检测置信度阈值（--detection-score-threshold）" hint="0~1，越低检出越多；留空使用模型推荐值">
                      <input
                        type="number"
                        min="0"
                        max="1"
                        step="0.05"
                        value={config.detection_score_threshold}
                        onChange={e => updateField("detection_score_threshold", e.target.value)}
                        placeholder="模型默认"
                      />
                    </Field>
                    <Field label="最大断帧补齐（--max-detection-gap）" hint="默认 2（LTX 始终至少补齐 3 帧）">
                      <input
                        type="number"
                        min="0"
                        max="1000"
                        value={config.max_detection_gap}
                        onChange={e => updateField("max_detection_gap", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="最短持续帧数（--min-detection-duration）" hint="短于该帧数视为误检丢弃，0 关闭，默认 2">
                      <input
                        type="number"
                        min="0"
                        max="1000"
                        value={config.min_detection_duration}
                        onChange={e => updateField("min_detection_duration", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="VR 投影模式（--vr-mode）">
                      <select value={config.vr_mode} onChange={e => updateField("vr_mode", e.target.value)}>
                        {VR_MODE_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <CheckboxField
                      label="场景切换检测（--scene-detection）"
                      hint="硬切镜头时截断跟踪片段，避免跨镜头串影（默认开启）"
                      checked={config.scene_detection}
                      onChange={v => updateField("scene_detection", v)}
                    />
                  </div>
                </Card>
              ) : null}

              {/* 5. 编码、帧率与画质后处理 */}
              {showSection("encoding") ? (
                <Card>
                  <CardHeader
                    eyebrow="编码与画质"
                    title="输出编码、帧率与滤镜"
                    description="CQ 数值越小画质越高体积越大；留空采用当前编码器推荐默认值。"
                  />
                  <div className="form-grid">
                    <Field label="输出编码格式（--codec）">
                      <select value={config.codec} onChange={e => updateField("codec", e.target.value)}>
                        {CODEC_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="编码器后端（--video-encoder）">
                      <select value={config.video_encoder} onChange={e => updateField("video_encoder", e.target.value)}>
                        {VIDEO_ENCODER_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="画质参数 CQ / CRF（--cq）" hint="NVIDIA 默认：H.264=25, HEVC=28, AV1=35；留空使用默认">
                      <input
                        type="number"
                        min="0"
                        max="63"
                        value={config.cq}
                        onChange={e => updateField("cq", e.target.value)}
                        placeholder="自动默认"
                      />
                    </Field>
                    <Field label="高帧率处理（--retarget-high-fps）" hint="60fps 降至 30fps 修复速度翻倍">
                      <select value={config.retarget_high_fps} onChange={e => updateField("retarget_high_fps", e.target.value)}>
                        {RETARGET_FPS_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="RTX 视频补帧（--frame-generation）" hint="2x 补帧（若前面 60→30 会补回 60），需 RTX 40/50">
                      <select value={config.frame_generation} onChange={e => updateField("frame_generation", e.target.value)}>
                        {FRAME_GEN_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="去隔行扫描（--deinterlace）" hint="老电视/DVD 隔行视频消除拉丝">
                      <select value={config.deinterlace} onChange={e => updateField("deinterlace", e.target.value)}>
                        {DEINTERLACE_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <Field label="GPU 锐化（--sharpen）" hint="0（关闭）~ 1（最强），等同 ffmpeg cas 滤镜">
                      <input
                        type="number"
                        min="0"
                        max="1"
                        step="0.05"
                        value={config.sharpen}
                        onChange={e => updateField("sharpen", e.target.value)}
                        placeholder="留空关闭"
                      />
                    </Field>
                    <Field label="调色 LUT 文件（--lut）" hint=".cube 1D/3D LUT 文件路径">
                      <input
                        value={config.lut}
                        onChange={e => updateField("lut", e.target.value)}
                        placeholder="留空不使用 LUT"
                      />
                    </Field>
                    <Field label="高级编码器参数（--encoder-settings）" hint='JSON 或 key=value，例如 rc-lookahead=32,bf=4' className="field-wide">
                      <input
                        value={config.encoder_settings}
                        onChange={e => updateField("encoder_settings", e.target.value)}
                        placeholder='例如：rc-lookahead=32,bf=4'
                      />
                    </Field>
                    <CheckboxField
                      label="双/三编码器拆分编码（--split-encode）"
                      hint="RTX 4090/5090 等多 NVENC 显卡加速 8K 超大视频 HEVC/AV1 编码"
                      checked={config.split_encode}
                      onChange={v => updateField("split_encode", v)}
                    />
                  </div>
                </Card>
              ) : null}

              {/* 6. 图片修复 (SD 1.5) */}
              {showSection("image") ? (
                <Card>
                  <CardHeader
                    eyebrow="静态图片"
                    title="SD 1.5 图片修复参数"
                    description="当 --input 为图片（或文件夹中的图片）时自动启用。"
                  />
                  <div className="form-grid">
                    <Field label="图片修复模型（--image-restoration-model-name）">
                      <select
                        value={config.image_restoration_model_name}
                        onChange={e => updateField("image_restoration_model_name", e.target.value)}
                      >
                        <option value="sd-15-jav">sd-15-jav（默认）</option>
                      </select>
                    </Field>
                    <Field label="推理步数（--sd15-steps）" hint="步数越多细节越丰富但越慢，默认 25">
                      <input
                        type="number"
                        min="1"
                        max="200"
                        value={config.sd15_steps}
                        onChange={e => updateField("sd15_steps", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="重绘强度（--sd15-strength）" hint="最高 0.7，默认 0.6">
                      <input
                        type="number"
                        min="0.05"
                        max="0.7"
                        step="0.05"
                        value={config.sd15_strength}
                        onChange={e => updateField("sd15_strength", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="随机种子（--sd15-seed）" hint="默认 0">
                      <input
                        type="number"
                        value={config.sd15_seed}
                        onChange={e => updateField("sd15_seed", Number(e.target.value))}
                      />
                    </Field>
                    <Field label="生成变体数量（--sd15-variants）" hint="保存 N 个不同种子版本便于挑选，默认 1">
                      <input
                        type="number"
                        min="1"
                        max="32"
                        value={config.sd15_variants}
                        onChange={e => updateField("sd15_variants", Number(e.target.value))}
                      />
                    </Field>
                    <CheckboxField
                      label="开启 FreeU 细节增强（--sd15-freeu）"
                      hint="如画面过度锐化可关闭（默认开启）"
                      checked={config.sd15_freeu}
                      onChange={v => updateField("sd15_freeu", v)}
                    />
                  </div>
                </Card>
              ) : null}

              {/* 7. 硬件、流媒体与导出后动作 */}
              {showSection("advanced") ? (
                <Card>
                  <CardHeader
                    eyebrow="高级运行"
                    title="GPU 硬件、HLS 串流与导出后动作"
                    description="指定多卡环境下的 GPU、精度与任务完成后的回调命令。"
                  />
                  <div className="form-grid">
                    <Field label="指定 GPU 设备（--device）" hint="例如 cuda:0、cuda:1；留空自动选择">
                      <input
                        value={config.device}
                        onChange={e => updateField("device", e.target.value)}
                        placeholder="例如：cuda:0"
                      />
                    </Field>
                    <Field label="批处理大小（--batch-size）" hint="留空使用模型默认">
                      <input
                        type="number"
                        min="1"
                        max="256"
                        value={config.batch_size}
                        onChange={e => updateField("batch_size", e.target.value)}
                        placeholder="默认"
                      />
                    </Field>
                    <Field label="日志级别（--log-level）">
                      <select value={config.log_level} onChange={e => updateField("log_level", e.target.value)}>
                        {LOG_LEVEL_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    <CheckboxField
                      label="FP16 半精度推理（--fp16）"
                      hint="显著减少显存占用且通常更快（默认开启）"
                      checked={config.fp16}
                      onChange={v => updateField("fp16", v)}
                    />
                    <CheckboxField
                      label="隐藏进度条（--no-progress）"
                      hint="日志更简洁"
                      checked={config.no_progress}
                      onChange={v => updateField("no_progress", v)}
                    />

                    <CheckboxField
                      label="启用 HLS 实时串流模式（--stream）"
                      hint="不写入文件，通过 HTTP 提供 VLC/浏览器实时播放（LTX 不支持串流）"
                      checked={config.stream}
                      onChange={v => updateField("stream", v)}
                    />
                    {config.stream ? (
                      <>
                        <Field label="串流监听地址（--stream-host）">
                          <input value={config.stream_host} onChange={e => updateField("stream_host", e.target.value)} />
                        </Field>
                        <Field label="串流端口（--stream-port）">
                          <input
                            type="number"
                            min="1"
                            max="65535"
                            value={config.stream_port}
                            onChange={e => updateField("stream_port", Number(e.target.value))}
                          />
                        </Field>
                        <Field label="HLS 分片时长秒数（--stream-segment-duration）">
                          <input
                            type="number"
                            min="0.5"
                            max="60"
                            step="0.5"
                            value={config.stream_segment_duration}
                            onChange={e => updateField("stream_segment_duration", Number(e.target.value))}
                          />
                        </Field>
                        <CheckboxField
                          label="不自动打开浏览器（--no-browser）"
                          checked={config.no_browser}
                          onChange={v => updateField("no_browser", v)}
                        />
                      </>
                    ) : null}

                    <Field label="全部导出完成后动作（--post-export-action）">
                      <select
                        value={config.post_export_action}
                        onChange={e => updateField("post_export_action", e.target.value)}
                      >
                        {POST_EXPORT_OPTIONS.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </Field>
                    {config.post_export_action === "command" ? (
                      <Field label="完成后执行命令（--post-export-command）" className="field-wide">
                        <input
                          value={config.post_export_command}
                          onChange={e => updateField("post_export_command", e.target.value)}
                          placeholder="例如：notify-send 'Jasna 完成'"
                        />
                      </Field>
                    ) : null}
                    <Field
                      label="单个视频导出后命令（--post-export-video-command）"
                      hint="支持变量：{input} {output} {output_dir} {output_stem} {output_suffix}"
                      className="field-wide"
                    >
                      <input
                        value={config.post_export_video_command}
                        onChange={e => updateField("post_export_video_command", e.target.value)}
                        placeholder="留空不执行"
                      />
                    </Field>
                  </div>
                </Card>
              ) : null}
            </div>

            {/* 右侧：命令预览 + 任务与实时日志 */}
            <div className="jasna-side-col">
              <Card>
                <CardHeader
                  eyebrow="CLI 预览"
                  title="实时生成命令"
                  description="与当前所选模型和参数实时同步，可直接复制或点右上角执行。"
                  actions={
                    <div className="jasna-btn-row">
                      <Button variant="secondary" size="sm" onClick={() => void handleCopyCommand()} disabled={!previewCmd}>
                        复制命令
                      </Button>
                      <Button size="sm" disabled={starting || !info?.exists} onClick={() => void handleStartTask()}>
                        {starting ? "启动中…" : "运行"}
                      </Button>
                    </div>
                  }
                />
                {previewError ? <p className="jasna-preview-err">{previewError}</p> : null}
                <pre className="jasna-cmd-box">{previewCmd || "正在生成命令…"}</pre>
                {info && !info.exists ? (
                  <p className="jasna-preview-err">未找到可执行文件：{info.binary_path}</p>
                ) : null}
              </Card>

              <Card>
                <CardHeader
                  eyebrow="后台任务"
                  title={`运行记录（${tasks.length}）`}
                  actions={
                    <Button variant="quiet" size="sm" onClick={() => void refreshTasks()}>刷新</Button>
                  }
                />
                {tasks.length === 0 ? (
                  <EmptyState title="暂无执行记录" detail="填写 --input 后点击「开始执行」，即可在后台运行并查看实时日志。" />
                ) : (
                  <div className="jasna-task-list">
                    {tasks.map(task => {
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
                          <div className="jasna-task-actions" onClick={e => e.stopPropagation()}>
                            {task.status === "running" ? (
                              <Button variant="danger" size="sm" onClick={() => void handleStopTask(task.id)}>停止</Button>
                            ) : (
                              <Button variant="quiet" size="sm" onClick={() => void handleDeleteTask(task.id)}>移除</Button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {selectedTask ? (
                  <div className="jasna-log-wrap">
                    <div className="jasna-log-head">
                      <span>任务日志 · {selectedTask.id}</span>
                      <span>退出码：{selectedTask.returncode ?? "-"}</span>
                    </div>
                    <pre className="jasna-log-box" ref={logBoxRef}>
                      {(selectedTask.logs && selectedTask.logs.length > 0)
                        ? selectedTask.logs.join("\n")
                        : "等待输出日志…"}
                    </pre>
                  </div>
                ) : null}
              </Card>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
