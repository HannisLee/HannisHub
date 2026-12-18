"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage, formatDate } from "../../lib/format";
import { useShell } from "../layout/shell-context";
import { Badge, Button, Card, CardHeader, ErrorState, Field, LoadingState } from "../ui/primitives";
import { RelayAsrCard, type AsrRelayStatus } from "./relay-asr-card";
import { RelayPromptsCard, type PromptsRelayStatus } from "./relay-prompts-card";
import { RelayRemoteCard } from "./relay-remote-card";

type RelayConfig = {
  enabled: boolean;
  upstream_base_url: string;
  upstream_api_key: string;
  relay_api_key: string;
  public_base_url: string;
  timeout_seconds: number;
  idle_stop_minutes: number;
  enabled_provider_ids: string[] | null;
  asr_enabled: boolean;
  asr_upstream_base_url: string;
  asr_upstream_api_key: string;
  asr_default_model: string;
  prompts_enabled: boolean;
};

type RelayProvider = {
  id: string;
  name: string;
  base_url: string;
  default_model: string;
  models: string[];
  has_api_key: boolean;
  enabled: boolean;
};

type RelayStatus = {
  config: RelayConfig;
  providers: RelayProvider[];
  active_requests: number;
  total_requests: number;
  failed_requests: number;
  auth_failures: number;
  last_request_at: string | null;
  last_error: string | null;
  asr_status?: AsrRelayStatus;
  prompts_status?: PromptsRelayStatus;
};

type RelayTestResult = {
  ok: boolean;
  mode: "models" | "chat";
  status_code: number | null;
  latency_ms: number;
  target_url: string;
  models?: string[];
  model?: string;
  reply?: string;
  detail: string;
};

export function RelaySettingsPanel() {
  const shell = useShell();
  const [status, setStatus] = useState<RelayStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [saveError, setSaveError] = useState("");
  const [showRelayKey, setShowRelayKey] = useState(false);
  const [showUpstreamKey, setShowUpstreamKey] = useState(false);

  // 表单草稿
  const [upstreamBaseUrl, setUpstreamBaseUrl] = useState("");
  const [upstreamApiKey, setUpstreamApiKey] = useState("");
  const [relayApiKey, setRelayApiKey] = useState("");
  const [publicBaseUrl, setPublicBaseUrl] = useState("");
  const [timeoutSeconds, setTimeoutSeconds] = useState("300");
  const [idleStopMinutes, setIdleStopMinutes] = useState("120");

  // 测试状态
  const [testingMode, setTestingMode] = useState<"models" | "chat" | null>(null);
  const [testError, setTestError] = useState("");
  const [testResult, setTestResult] = useState<RelayTestResult | null>(null);
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([]);
  const [testTarget, setTestTarget] = useState<string>("upstream");
  const [testModel, setTestModel] = useState("");
  const [testMessage, setTestMessage] = useState("请简短回复 OK");
  const [browserOrigin, setBrowserOrigin] = useState("");
  const [showEmbeddedWebui, setShowEmbeddedWebui] = useState(false);
  const [webuiFrameKey, setWebuiFrameKey] = useState(0);

  useEffect(() => {
    if (typeof window !== "undefined") {
      setBrowserOrigin(window.location.origin);
    }
  }, []);

  const syncForm = useCallback((cfg: RelayConfig) => {
    setUpstreamBaseUrl(cfg.upstream_base_url || "");
    setUpstreamApiKey(cfg.upstream_api_key || "");
    setRelayApiKey(cfg.relay_api_key || "");
    setPublicBaseUrl(cfg.public_base_url || "");
    setTimeoutSeconds(String(cfg.timeout_seconds || 300));
    setIdleStopMinutes(String(cfg.idle_stop_minutes ?? 120));
  }, []);

  const refreshStatus = useCallback(async (syncInputs: boolean) => {
    try {
      const data = await apiFetch<RelayStatus>(API_PATHS.llmRelay);
      setStatus(data);
      setLoadError("");
      if (syncInputs) syncForm(data.config);
    } catch (error) {
      setLoadError(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }, [syncForm]);

  useEffect(() => {
    if (!shell?.admin) return;
    void refreshStatus(true);
    const timer = window.setInterval(() => {
      void refreshStatus(false);
    }, 10_000);
    return () => window.clearInterval(timer);
  }, [shell?.admin, refreshStatus]);

  if (!shell?.admin) return null;

  async function toggleEnabled(nextEnabled: boolean) {
    setBusy(true);
    setSaveError("");
    setNotice("");
    try {
      const data = await apiFetch<RelayStatus>(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({
          enabled: nextEnabled,
          upstream_base_url: upstreamBaseUrl.trim(),
          upstream_api_key: upstreamApiKey.trim(),
          relay_api_key: relayApiKey.trim(),
          public_base_url: publicBaseUrl.trim(),
          timeout_seconds: Number(timeoutSeconds) || 300,
          idle_stop_minutes: Number(idleStopMinutes),
        }),
      });
      setStatus(data);
      syncForm(data.config);
      setNotice(nextEnabled ? "中转站已启用。" : "中转站已停用。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function saveConfig(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaveError("");
    setNotice("");
    const parsedTimeout = Number(timeoutSeconds);
    const parsedIdleMinutes = Number(idleStopMinutes);
    try {
      const data = await apiFetch<RelayStatus>(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({
          upstream_base_url: upstreamBaseUrl.trim(),
          upstream_api_key: upstreamApiKey.trim(),
          relay_api_key: relayApiKey.trim(),
          public_base_url: publicBaseUrl.trim(),
          timeout_seconds: Number.isFinite(parsedTimeout) ? parsedTimeout : 0,
          idle_stop_minutes: Number.isFinite(parsedIdleMinutes) ? parsedIdleMinutes : -1,
        }),
      });
      setStatus(data);
      syncForm(data.config);
      setNotice("中转站配置已保存并立即生效。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function rotateKey() {
    setBusy(true);
    setSaveError("");
    setNotice("");
    try {
      const data = await apiFetch<RelayStatus>(`${API_PATHS.llmRelay}/rotate-key`, { method: "POST" });
      setStatus(data);
      syncForm(data.config);
      setShowRelayKey(true);
      setNotice("已生成新的中转 API Key 并立即生效，请同步更新外部客户端。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function toggleProvider(providerId: string, nextEnabled: boolean) {
    if (!status) return;
    setBusy(true);
    setSaveError("");
    setNotice("");
    const currentEnabled = status.providers.filter(p => p.enabled).map(p => p.id);
    const nextIds = nextEnabled
      ? Array.from(new Set([...currentEnabled, providerId]))
      : currentEnabled.filter(id => id !== providerId);
    try {
      const data = await apiFetch<RelayStatus>(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({ enabled_provider_ids: nextIds }),
      });
      setStatus(data);
      setNotice(nextEnabled ? "已将该供应商接入中转站路由。" : "已从该中转站路由中停用该供应商。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function runTest(mode: "models" | "chat") {
    setTestingMode(mode);
    setTestError("");
    const isProviderTarget = testTarget !== "upstream";
    try {
      const result = await apiFetch<RelayTestResult>(`${API_PATHS.llmRelay}/test`, {
        method: "POST",
        body: jsonBody({
          mode,
          provider_id: isProviderTarget ? testTarget : undefined,
          upstream_base_url: isProviderTarget ? undefined : upstreamBaseUrl.trim(),
          upstream_api_key: isProviderTarget ? undefined : upstreamApiKey.trim(),
          model: mode === "chat" ? testModel.trim() : undefined,
          message: mode === "chat" ? testMessage.trim() : undefined,
        }),
      });
      setTestResult(result);
      if (result.models && result.models.length > 0) {
        setDiscoveredModels(result.models);
        if (!testModel.trim()) {
          setTestModel(result.models[0]);
        }
      }
      if (result.model && !testModel.trim()) {
        setTestModel(result.model);
      }
    } catch (error) {
      setTestError(errorMessage(error));
    } finally {
      setTestingMode(null);
    }
  }

  async function copyField(label: string, value: string) {
    if (!value) return;
    const ok = await copyToClipboard(value);
    setNotice(ok ? `已复制${label}。` : `复制${label}失败，请手动选中复制。`);
  }

  const cfg = status?.config;
  const effectiveOrigin = (cfg?.public_base_url || browserOrigin || "https://<你的域名>").replace(/\/+$/, "");
  const externalBaseUrl = `${effectiveOrigin}/relay/v1`;
  const webuiExternalUrl = `${effectiveOrigin}/relay-webui/`;
  const webuiUpstreamTarget = (cfg?.upstream_base_url || "").replace(/\/+$/, "").replace(/\/v1$/, "");
  const hasSavedUpstream = Boolean(cfg?.upstream_base_url);
  const curlModelsCmd = cfg
    ? `curl "${externalBaseUrl}/models" \\\n  -H "Authorization: Bearer ${cfg.relay_api_key}"`
    : "";
  const curlChatCmd = cfg
    ? `curl "${externalBaseUrl}/chat/completions" \\\n  -H "Content-Type: application/json" \\\n  -H "Authorization: Bearer ${cfg.relay_api_key}" \\\n  -d '{"model":"${testModel.trim() || "your-model"}","messages":[{"role":"user","content":"Hello"}]}'`
    : "";

  return (
    <>
      <header className="page-header">
        <div>
          <h1 className="page-title">中转站</h1>
          <p className="page-description">接收外网 OpenAI / Anthropic 兼容请求及 ASR 语音转写请求，校验中转密钥后转发至内网 LLM / ASR 服务，支持 SSE 流式输出与实时语音分片。</p>
        </div>
      </header>

      {loading ? <LoadingState label="正在读取中转站配置…" /> : null}
      {loadError ? <ErrorState message={loadError} /> : null}

      {status && cfg ? (
        <div className="stack-grid">
          <RelayRemoteCard onUpstreamChanged={() => void refreshStatus(true)} />

          <Card>
            <CardHeader
              title="运行状态"
              description={cfg.enabled
                ? `正在将外网 ${externalBaseUrl} 的请求转发至 ${cfg.upstream_base_url}。`
                : "当前已停用；启用后外部客户端携带中转 API Key 即可通过本站访问内网 LLM API。"}
              titleActions={
                <Badge tone={cfg.enabled ? "success" : "neutral"}>
                  {cfg.enabled ? "已启用" : "已停用"}
                </Badge>
              }
              actions={
                <Button
                  type="button"
                  variant={cfg.enabled ? "secondary" : "primary"}
                  disabled={busy}
                  onClick={() => void toggleEnabled(!cfg.enabled)}
                >
                  {cfg.enabled ? "停用中转" : "启用中转"}
                </Button>
              }
            />

            {status.last_error ? (
              <p role="alert" className="card-footer-note" style={{ color: "var(--status-error, #e5534b)" }}>
                最近错误：{status.last_error}
              </p>
            ) : null}

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))",
                gap: 12,
                marginTop: 12,
              }}
            >
              <div>
                <div className="field-hint">进行中请求</div>
                <div style={{ fontSize: 18, fontWeight: 600 }}>{status.active_requests}</div>
              </div>
              <div>
                <div className="field-hint">累计转发</div>
                <div style={{ fontSize: 18, fontWeight: 600 }}>{status.total_requests}</div>
              </div>
              <div>
                <div className="field-hint">转发失败</div>
                <div style={{ fontSize: 18, fontWeight: 600 }}>{status.failed_requests}</div>
              </div>
              <div>
                <div className="field-hint">鉴权失败</div>
                <div style={{ fontSize: 18, fontWeight: 600 }}>{status.auth_failures}</div>
              </div>
              <div>
                <div className="field-hint">最近请求</div>
                <div style={{ fontSize: 14, fontWeight: 500, marginTop: 4 }}>
                  {status.last_request_at ? formatDate(status.last_request_at) : "暂无"}
                </div>
              </div>
            </div>

            <div
              style={{
                display: "grid",
                gap: 10,
                marginTop: 16,
                padding: 12,
                borderRadius: 8,
                background: "var(--surface-2, rgba(255,255,255,0.03))",
                border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
              }}
            >
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <div style={{ minWidth: 0 }}>
                  <div className="field-hint">外网接入地址（OpenAI Base URL）</div>
                  <code style={{ fontSize: 13, wordBreak: "break-all" }}>{externalBaseUrl}</code>
                </div>
                <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("外网接入地址", externalBaseUrl)}>
                  复制地址
                </Button>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <div style={{ minWidth: 0 }}>
                  <div className="field-hint">中转 API Key（外部客户端填写此密钥）</div>
                  <code style={{ fontSize: 13, wordBreak: "break-all" }}>
                    {showRelayKey ? cfg.relay_api_key : `${cfg.relay_api_key.slice(0, 10)}••••••••••••`}
                  </code>
                </div>
                <div style={{ display: "flex", gap: 8 }}>
                  <Button type="button" variant="secondary" size="sm" onClick={() => setShowRelayKey(v => !v)}>
                    {showRelayKey ? "隐藏" : "显示"}
                  </Button>
                  <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("中转 API Key", cfg.relay_api_key)}>
                    复制密钥
                  </Button>
                </div>
              </div>
            </div>
          </Card>

          {status.asr_status ? (
            <RelayAsrCard
              config={cfg}
              asrStatus={status.asr_status}
              effectiveOrigin={effectiveOrigin}
              onStatusUpdated={next => {
                const typed = next as RelayStatus;
                setStatus(typed);
                syncForm(typed.config);
              }}
            />
          ) : null}

          {status.prompts_status ? (
            <RelayPromptsCard
              config={cfg}
              promptsStatus={status.prompts_status}
              effectiveOrigin={effectiveOrigin}
              onStatusUpdated={next => {
                const typed = next as RelayStatus;
                setStatus(typed);
                syncForm(typed.config);
              }}
            />
          ) : null}

          <Card>
            <CardHeader
              title="供应商模型（复用 AI 能力）"
              description="自动复用「AI 能力」中已配置的供应商与模型；外网调用 /relay/v1 时按请求体中的 model 自动路由（也支持 供应商名/模型名），未命中则默认转发到内网 llama.cpp。调用云端供应商不会刷新内网显卡空闲计时。"
              actions={
                <Link href="/settings" className="button button-secondary button-sm" style={{ textDecoration: "none" }}>
                  管理 AI 能力
                </Link>
              }
            />

            {status.providers.length === 0 ? (
              <p className="field-hint">「AI 能力」中尚未配置任何带接口地址的供应商，可点击右上角前往添加。</p>
            ) : (
              <div style={{ display: "grid", gap: 10 }}>
                {status.providers.map(provider => (
                  <div
                    key={provider.id}
                    style={{
                      display: "grid",
                      gap: 8,
                      padding: 12,
                      borderRadius: 8,
                      background: "var(--surface-2, rgba(255,255,255,0.03))",
                      border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                      opacity: provider.enabled ? 1 : 0.65,
                    }}
                  >
                    <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <label className="check-choice" style={{ margin: 0, fontWeight: 600 }}>
                        <input
                          type="checkbox"
                          role="switch"
                          checked={provider.enabled}
                          disabled={busy}
                          onChange={event => void toggleProvider(provider.id, event.currentTarget.checked)}
                        />
                        {provider.name}
                      </label>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <Badge tone={provider.has_api_key ? "success" : "warning"}>
                          {provider.has_api_key ? "已配密钥" : "无密钥"}
                        </Badge>
                        <code className="field-hint" style={{ fontSize: 12 }}>{provider.base_url}</code>
                      </div>
                    </div>

                    {provider.models.length > 0 ? (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                        {provider.models.map(modelName => (
                          <Button
                            key={modelName}
                            type="button"
                            variant={testTarget === provider.id && testModel === modelName ? "primary" : "secondary"}
                            size="sm"
                            onClick={() => {
                              setTestTarget(provider.id);
                              setTestModel(modelName);
                              void copyField(`模型名 ${modelName}`, modelName);
                            }}
                          >
                            {modelName}
                          </Button>
                        ))}
                      </div>
                    ) : (
                      <span className="field-hint">暂未拉取模型列表（可在「AI 能力」中拉取或直接用 {provider.name}/模型名 调用）</span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </Card>

          <Card>
            <CardHeader
              title="llama.cpp WebUI"
              description={hasSavedUpstream
                ? `通过本站反向代理直接访问内网 llama.cpp 自带的网页对话界面（目标：${webuiUpstreamTarget}），受管理员登录态保护。`
                : "请先在下方填写并保存内网 LLM API 地址，即可直接通过本站打开 llama.cpp WebUI。"}
              actions={
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {hasSavedUpstream ? (
                    <a
                      href="/relay-webui/"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="button button-primary button-sm"
                      style={{ textDecoration: "none" }}
                    >
                      新标签页打开
                    </a>
                  ) : (
                    <Button type="button" variant="primary" size="sm" disabled>
                      新标签页打开
                    </Button>
                  )}
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={!hasSavedUpstream}
                    onClick={() => setShowEmbeddedWebui(v => !v)}
                  >
                    {showEmbeddedWebui ? "收起内嵌" : "内嵌打开"}
                  </Button>
                  {showEmbeddedWebui ? (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setWebuiFrameKey(k => k + 1)}
                    >
                      刷新
                    </Button>
                  ) : null}
                </div>
              }
            />

            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
                padding: 12,
                borderRadius: 8,
                background: "var(--surface-2, rgba(255,255,255,0.03))",
                border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
              }}
            >
              <div style={{ minWidth: 0 }}>
                <div className="field-hint">WebUI 访问地址（登录管理员后外网可直接访问）</div>
                <code style={{ fontSize: 13, wordBreak: "break-all" }}>{webuiExternalUrl}</code>
              </div>
              <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("WebUI 地址", webuiExternalUrl)}>
                复制链接
              </Button>
            </div>

            {showEmbeddedWebui && hasSavedUpstream ? (
              <div
                style={{
                  marginTop: 12,
                  borderRadius: 8,
                  overflow: "hidden",
                  border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                  background: "var(--surface-1, #141414)",
                }}
              >
                <iframe
                  key={webuiFrameKey}
                  src="/relay-webui/"
                  title="llama.cpp WebUI"
                  style={{ width: "100%", height: "72vh", minHeight: 520, border: 0, display: "block" }}
                />
              </div>
            ) : null}
          </Card>

          <Card>
            <CardHeader
              title="转发配置"
              description="外网请求经 /relay/* 进入并校验中转 API Key，再转发到下方内网 LLM API 地址；自动兼容路径中是否包含 /v1。"
            />
            <form onSubmit={saveConfig} style={{ display: "grid", gap: 14 }}>
              <Field label="内网 LLM API 地址" hint="例如 http://192.168.1.100:8000/v1 或 http://127.0.0.1:8083">
                <input
                  type="url"
                  placeholder="http://127.0.0.1:8000/v1"
                  value={upstreamBaseUrl}
                  onChange={event => setUpstreamBaseUrl(event.target.value)}
                  disabled={busy}
                />
              </Field>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 }}>
                <Field label="内网 API Key（可选）" hint="内网服务不需要鉴权时留空；填写后会自动替换转发请求头中的密钥">
                  <div style={{ display: "flex", gap: 8 }}>
                    <input
                      type={showUpstreamKey ? "text" : "password"}
                      placeholder="留空表示无密钥"
                      value={upstreamApiKey}
                      onChange={event => setUpstreamApiKey(event.target.value)}
                      disabled={busy}
                      style={{ flex: 1, minWidth: 0 }}
                    />
                    <Button type="button" variant="secondary" size="sm" onClick={() => setShowUpstreamKey(v => !v)}>
                      {showUpstreamKey ? "隐藏" : "显示"}
                    </Button>
                  </div>
                </Field>

                <Field label="中转 API Key" hint="至少 8 位字符，用于保护外网 /relay/* 接口">
                  <div style={{ display: "flex", gap: 8 }}>
                    <input
                      type={showRelayKey ? "text" : "password"}
                      value={relayApiKey}
                      onChange={event => setRelayApiKey(event.target.value)}
                      disabled={busy}
                      required
                      style={{ flex: 1, minWidth: 0 }}
                    />
                    <Button type="button" variant="secondary" size="sm" disabled={busy} onClick={() => void rotateKey()}>
                      重新生成
                    </Button>
                  </div>
                </Field>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 }}>
                <Field label="请求超时（秒）" hint="范围 10–1800 秒，长上下文推理建议保持 300 秒以上">
                  <input
                    type="number"
                    min={10}
                    max={1800}
                    value={timeoutSeconds}
                    onChange={event => setTimeoutSeconds(event.target.value)}
                    disabled={busy}
                    required
                  />
                </Field>

                <Field label="空闲自动停止远端模型（分钟）" hint="默认 120 分钟（2 小时）无请求后自动停机；填 0 表示关闭">
                  <input
                    type="number"
                    min={0}
                    max={1440}
                    value={idleStopMinutes}
                    onChange={event => setIdleStopMinutes(event.target.value)}
                    disabled={busy}
                    required
                  />
                </Field>

                <Field label="外网基础地址（可选备注）" hint="留空则默认使用当前浏览器访问域名，仅用于生成上方地址与 curl 示例">
                  <input
                    type="url"
                    placeholder="例如 https://hub.example.com"
                    value={publicBaseUrl}
                    onChange={event => setPublicBaseUrl(event.target.value)}
                    disabled={busy}
                  />
                </Field>
              </div>

              {saveError ? <ErrorState message={saveError} /> : null}
              {notice ? <p className="card-footer-note">{notice}</p> : null}

              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <Button type="submit" variant="primary" disabled={busy}>
                  保存配置
                </Button>
              </div>
            </form>
          </Card>

          <Card>
            <CardHeader
              title="测试 API 接口"
              description="选择内网默认服务或任意 AI 能力供应商，发起连通性与对话测试。"
            />
            <div style={{ display: "grid", gap: 14 }}>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-end" }}>
                <Field label="测试目标" hint="内网默认使用上方表单地址；供应商直接复用 AI 能力配置">
                  <select
                    value={testTarget}
                    onChange={event => {
                      const nextTarget = event.target.value;
                      setTestTarget(nextTarget);
                      if (nextTarget === "upstream") {
                        setTestModel("");
                      } else {
                        const found = status.providers.find(p => p.id === nextTarget);
                        setTestModel(found?.default_model || found?.models[0] || "");
                      }
                    }}
                    disabled={testingMode !== null}
                  >
                    <option value="upstream">内网默认（llama.cpp）</option>
                    {status.providers.map(p => (
                      <option key={p.id} value={p.id}>
                        供应商：{p.name}
                      </option>
                    ))}
                  </select>
                </Field>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={testingMode !== null || (testTarget === "upstream" && !upstreamBaseUrl.trim())}
                  onClick={() => void runTest("models")}
                >
                  {testingMode === "models" ? "测试中…" : "测试连通 / 拉取模型"}
                </Button>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 }}>
                <Field label="测试模型" hint="可点击上方供应商模型标签或先拉取模型后选择，也可手动填写">
                  <input
                    type="text"
                    list="relay-discovered-models"
                    placeholder="留空则自动尝试首个可用模型"
                    value={testModel}
                    onChange={event => setTestModel(event.target.value)}
                    disabled={testingMode !== null}
                  />
                  <datalist id="relay-discovered-models">
                    {discoveredModels.map(name => (
                      <option key={name} value={name} />
                    ))}
                  </datalist>
                </Field>

                <Field label="测试消息" hint="发送一条简短消息验证 /v1/chat/completions">
                  <input
                    type="text"
                    value={testMessage}
                    onChange={event => setTestMessage(event.target.value)}
                    disabled={testingMode !== null}
                  />
                </Field>
              </div>

              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <Button
                  type="button"
                  variant="primary"
                  disabled={testingMode !== null || (testTarget === "upstream" && !upstreamBaseUrl.trim())}
                  onClick={() => void runTest("chat")}
                >
                  {testingMode === "chat" ? "对话测试中…" : "测试对话接口"}
                </Button>
              </div>

              {testError ? <ErrorState message={testError} /> : null}

              {testResult ? (
                <div
                  style={{
                    display: "grid",
                    gap: 8,
                    padding: 12,
                    borderRadius: 8,
                    background: "var(--surface-2, rgba(255,255,255,0.03))",
                    border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                  }}
                >
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                    <Badge tone={testResult.ok ? "success" : "error"}>
                      {testResult.ok ? "测试通过" : "测试失败"}
                    </Badge>
                    <span className="field-hint">
                      耗时 {testResult.latency_ms} ms
                      {testResult.status_code !== null ? ` · HTTP ${testResult.status_code}` : ""}
                    </span>
                  </div>
                  <div style={{ fontSize: 13 }}>{testResult.detail}</div>
                  <div className="field-hint" style={{ wordBreak: "break-all" }}>
                    目标地址：{testResult.target_url}
                  </div>
                  {testResult.models && testResult.models.length > 0 ? (
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
                      {testResult.models.map(name => (
                        <Button
                          key={name}
                          type="button"
                          variant={testModel === name ? "primary" : "secondary"}
                          size="sm"
                          onClick={() => setTestModel(name)}
                        >
                          {name}
                        </Button>
                      ))}
                    </div>
                  ) : null}
                  {testResult.mode === "chat" && testResult.reply ? (
                    <pre
                      style={{
                        margin: 0,
                        padding: 10,
                        borderRadius: 6,
                        background: "var(--surface-1, rgba(0,0,0,0.2))",
                        fontSize: 13,
                        whiteSpace: "pre-wrap",
                        wordBreak: "break-word",
                      }}
                    >
                      {testResult.reply}
                    </pre>
                  ) : null}
                </div>
              ) : null}

              <div style={{ display: "grid", gap: 8, marginTop: 4 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <span className="field-hint">外网 curl 测试示例（模型列表）</span>
                  <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("curl 模型列表命令", curlModelsCmd)}>
                    复制命令
                  </Button>
                </div>
                <pre
                  style={{
                    margin: 0,
                    padding: 10,
                    borderRadius: 6,
                    background: "var(--surface-2, rgba(255,255,255,0.03))",
                    border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                    fontSize: 12,
                    overflowX: "auto",
                  }}
                >
                  {curlModelsCmd}
                </pre>

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginTop: 4 }}>
                  <span className="field-hint">外网 curl 测试示例（对话补全）</span>
                  <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("curl 对话命令", curlChatCmd)}>
                    复制命令
                  </Button>
                </div>
                <pre
                  style={{
                    margin: 0,
                    padding: 10,
                    borderRadius: 6,
                    background: "var(--surface-2, rgba(255,255,255,0.03))",
                    border: "1px solid var(--border-subtle, rgba(255,255,255,0.08))",
                    fontSize: 12,
                    overflowX: "auto",
                  }}
                >
                  {curlChatCmd}
                </pre>
              </div>
            </div>
          </Card>
        </div>
      ) : null}
    </>
  );
}
