"use client";

import { useEffect, useState, type FormEvent } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage, formatDate } from "../../lib/format";
import { Badge, Button, Card, CardHeader, ErrorState, Field } from "../ui/primitives";

export type AsrLocalStatus = {
  available: boolean;
  name: string;
  port: number | null;
  model: string;
};

export type AsrRelayStatus = {
  effective_source: "custom" | "local" | "none";
  local_asr: AsrLocalStatus;
  total_requests: number;
  failed_requests: number;
  last_request_at: string | null;
  last_error: string | null;
};

export type AsrRelayConfigSlice = {
  relay_api_key: string;
  asr_enabled: boolean;
  asr_upstream_base_url: string;
  asr_upstream_api_key: string;
  asr_default_model: string;
};

type AsrTestResult = {
  ok: boolean;
  source: "custom" | "local" | "none";
  status_code: number | null;
  latency_ms: number;
  target_url: string;
  model: string;
  text: string;
  detail: string;
};

export function buildRealtimeAsrPrompt(origin: string, apiKey: string): string {
  const cleanOrigin = origin.replace(/\/+$/, "");
  const realtimeUrl = `${cleanOrigin}/relay/asr/realtime`;
  const openaiUrl = `${cleanOrigin}/relay/v1/audio/transcriptions`;
  const healthUrl = `${cleanOrigin}/relay/asr/health`;
  return `请为当前项目接入 HannisHub ASR 中转站，实现「边录音、边实时滚动出字、停顿自动定稿」的语音输入功能。

## 1. 中转站接口信息
- 鉴权方式：所有请求均在 Header 中携带 \`Authorization: Bearer ${apiKey}\`（也兼容 \`x-api-key\`），服务端已开启 CORS，前端或本地程序均可直连。
- 低延迟实时分片接口：\`POST ${realtimeUrl}\`
  - 支持直接上传 16kHz / 16-bit / 单声道 WAV 原始二进制（\`Content-Type: audio/wav\`），也支持 \`multipart/form-data\`（字段名 \`file\`，可选 \`language\`）。
  - 返回 JSON：\`{"text": "识别出的文字", "engine": "local" | "custom"}\`（已自动清洗 Qwen3-ASR 标签）。
- OpenAI 兼容转写接口（适合整段音频 / 离线兜底）：\`POST ${openaiUrl}\`
  - 标准 \`multipart/form-data\`，字段 \`file\`、\`model\`（可填 \`whisper-1\` 或留空，服务端自动映射本机 ASR 模型）、\`response_format=json\`。
- 健康检查接口：\`GET ${healthUrl}\`

## 2. 实时滚动出字实现规范（参考 HannisHub 方案）
1. **音频采集与重采样**：
   - 浏览器端使用 \`navigator.mediaDevices.getUserMedia({ audio: true })\` + \`AudioContext\` 采集 PCM；桌面/本地程序（Python / Electron / Swift 等）直接以 16kHz、16-bit、单声道 PCM 采集。
   - 若采样率不是 16kHz，线性重采样为 16000Hz Int16 PCM，并按需封装标准 44 字节 WAV 头。
2. **轻量能量 VAD + 预卷缓冲**：
   - 计算每帧 RMS 音量，阈值约 \`0.012\`；保留 \`0.35s\` 预卷（pre-roll）缓冲避免吃掉首字。
   - 检测到说话后持续累积当前句 PCM；静音持续 \`750ms\` 或单句达到 \`12s\` 时触发定稿。
3. **滚动预览（partial）+ 串行定稿（committed）**：
   - 说话过程中，当当前句时长 >= \`0.45s\` 且距上次预览 >= \`900ms\` 且无进行中的预览请求时，将当前句至今的 WAV POST 到 \`${realtimeUrl}\`，更新 \`partial\` 预览文本（新句开始或停止录音时用 \`AbortController\` 取消未完成的旧预览）。
   - 停顿或到达最大句长时，将整句 WAV（>= \`0.25s\`）推入串行定稿队列请求 \`${realtimeUrl}\`，成功后将结果拼接到 \`committed\`，并清空对应句子的 \`partial\`。
   - 界面实时显示 \`joinTranscript(committed, partial)\`（英文/数字边界补空格，中文直接衔接），即可实现流畅的实时滚动出字。
4. **停止收尾与容错**：
   - 点击停止时先定稿最后一段缓冲，等待定稿队列完成再输出最终文本。
   - 若单次分片网络失败，仅提示状态不中断录音，并在需要时支持整段音频走 \`${openaiUrl}\` 兜底。`;
}

export function RelayAsrCard({
  config,
  asrStatus,
  effectiveOrigin,
  onStatusUpdated,
}: {
  config: AsrRelayConfigSlice;
  asrStatus: AsrRelayStatus;
  effectiveOrigin: string;
  onStatusUpdated: (nextStatus: unknown) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [saveError, setSaveError] = useState("");
  const [showUpstreamKey, setShowUpstreamKey] = useState(false);
  const [showPrompt, setShowPrompt] = useState(false);

  const [asrUpstreamBaseUrl, setAsrUpstreamBaseUrl] = useState(config.asr_upstream_base_url || "");
  const [asrUpstreamApiKey, setAsrUpstreamApiKey] = useState(config.asr_upstream_api_key || "");
  const [asrDefaultModel, setAsrDefaultModel] = useState(config.asr_default_model || "");

  const [testing, setTesting] = useState(false);
  const [testError, setTestError] = useState("");
  const [testResult, setTestResult] = useState<AsrTestResult | null>(null);

  useEffect(() => {
    setAsrUpstreamBaseUrl(config.asr_upstream_base_url || "");
    setAsrUpstreamApiKey(config.asr_upstream_api_key || "");
    setAsrDefaultModel(config.asr_default_model || "");
  }, [config.asr_upstream_base_url, config.asr_upstream_api_key, config.asr_default_model]);

  async function toggleAsrEnabled(nextEnabled: boolean) {
    setBusy(true);
    setSaveError("");
    setNotice("");
    try {
      const data = await apiFetch(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({
          asr_enabled: nextEnabled,
          asr_upstream_base_url: asrUpstreamBaseUrl.trim(),
          asr_upstream_api_key: asrUpstreamApiKey.trim(),
          asr_default_model: asrDefaultModel.trim(),
        }),
      });
      onStatusUpdated(data);
      setNotice(nextEnabled ? "ASR 语音中转已启用。" : "ASR 语音中转已停用。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function saveAsrConfig(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaveError("");
    setNotice("");
    try {
      const data = await apiFetch(API_PATHS.llmRelay, {
        method: "PUT",
        body: jsonBody({
          asr_upstream_base_url: asrUpstreamBaseUrl.trim(),
          asr_upstream_api_key: asrUpstreamApiKey.trim(),
          asr_default_model: asrDefaultModel.trim(),
        }),
      });
      onStatusUpdated(data);
      setNotice("ASR 中转配置已保存并立即生效。");
    } catch (error) {
      setSaveError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  async function runAsrTest() {
    setTesting(true);
    setTestError("");
    try {
      const result = await apiFetch<AsrTestResult>(`${API_PATHS.llmRelay}/test-asr`, {
        method: "POST",
        body: jsonBody({
          asr_upstream_base_url: asrUpstreamBaseUrl.trim(),
          asr_upstream_api_key: asrUpstreamApiKey.trim(),
          asr_default_model: asrDefaultModel.trim(),
        }),
      });
      setTestResult(result);
    } catch (error) {
      setTestError(errorMessage(error));
    } finally {
      setTesting(false);
    }
  }

  async function copyField(label: string, value: string) {
    if (!value) return;
    const ok = await copyToClipboard(value);
    setNotice(ok ? `已复制${label}。` : `复制${label}失败，请手动选中复制。`);
  }

  const openaiTranscribeUrl = `${effectiveOrigin}/relay/v1/audio/transcriptions`;
  const realtimeAsrUrl = `${effectiveOrigin}/relay/asr/realtime`;
  const curlAsrCmd = `curl -X POST "${openaiTranscribeUrl}" \\\n  -H "Authorization: Bearer ${config.relay_api_key}" \\\n  -F "file=@sample.wav" \\\n  -F "model=whisper-1"`;
  const realtimePrompt = buildRealtimeAsrPrompt(effectiveOrigin, config.relay_api_key);

  const sourceLabel =
    asrStatus.effective_source === "custom"
      ? "自定义内网 ASR"
      : asrStatus.effective_source === "local"
        ? `本机受管 ASR（${asrStatus.local_asr.name}）`
        : "未就绪（本机 ASR 未运行）";

  return (
    <Card>
      <CardHeader
        title="ASR 语音中转"
        description="对外提供 OpenAI 兼容 /v1/audio/transcriptions 与低延迟实时分片 /relay/asr/realtime 接口，复用上方「中转 API Key」鉴权，默认自动转发至本机运行中的受管 ASR 服务。"
        titleActions={
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <Badge tone={config.asr_enabled ? "success" : "neutral"}>
              {config.asr_enabled ? "已启用" : "已停用"}
            </Badge>
            <Badge tone={asrStatus.effective_source !== "none" ? "success" : "warning"}>
              {sourceLabel}
            </Badge>
          </div>
        }
        actions={
          <Button
            type="button"
            variant={config.asr_enabled ? "secondary" : "primary"}
            disabled={busy}
            onClick={() => void toggleAsrEnabled(!config.asr_enabled)}
          >
            {config.asr_enabled ? "停用 ASR 中转" : "启用 ASR 中转"}
          </Button>
        }
      />

      {asrStatus.last_error ? (
        <p role="alert" className="card-footer-note" style={{ color: "var(--status-error, #e5534b)" }}>
          最近错误：{asrStatus.last_error}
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
          <div className="field-hint">累计转写</div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>{asrStatus.total_requests}</div>
        </div>
        <div>
          <div className="field-hint">转发失败</div>
          <div style={{ fontSize: 18, fontWeight: 600 }}>{asrStatus.failed_requests}</div>
        </div>
        <div>
          <div className="field-hint">当前路由</div>
          <div style={{ fontSize: 14, fontWeight: 500, marginTop: 4 }}>{sourceLabel}</div>
        </div>
        <div>
          <div className="field-hint">最近请求</div>
          <div style={{ fontSize: 14, fontWeight: 500, marginTop: 4 }}>
            {asrStatus.last_request_at ? formatDate(asrStatus.last_request_at) : "暂无"}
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
            <div className="field-hint">OpenAI 兼容转写地址（本地软件配 Whisper / ASR 时使用）</div>
            <code style={{ fontSize: 13, wordBreak: "break-all" }}>{openaiTranscribeUrl}</code>
          </div>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("OpenAI 转写地址", openaiTranscribeUrl)}>
            复制地址
          </Button>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
          <div style={{ minWidth: 0 }}>
            <div className="field-hint">低延迟实时滚动分片接口（支持 raw audio/wav 或 multipart）</div>
            <code style={{ fontSize: 13, wordBreak: "break-all" }}>{realtimeAsrUrl}</code>
          </div>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("实时转写接口地址", realtimeAsrUrl)}>
            复制地址
          </Button>
        </div>

        <div className="field-hint">
          鉴权密钥直接复用上方「中转 API Key」（Header 携带 <code>Authorization: Bearer &lt;中转 API Key&gt;</code>）。
          {asrStatus.local_asr.available
            ? ` 本机受管 ASR 运行中（端口 ${asrStatus.local_asr.port}，模型 ${asrStatus.local_asr.model}）。`
            : " 当前本机受管 ASR 未运行，可在「模型管理」启动或在下方填写自定义内网 ASR 地址。"}
        </div>
      </div>

      <form onSubmit={saveAsrConfig} style={{ display: "grid", gap: 14, marginTop: 16 }}>
        <Field
          label="自定义内网 ASR 地址（可选）"
          hint="留空则自动复用本机运行中的受管 ASR 服务（推荐）；填写则转发至指定内网地址，例如 http://127.0.0.1:8000"
        >
          <input
            type="url"
            placeholder="留空自动使用本机受管 ASR"
            value={asrUpstreamBaseUrl}
            onChange={event => setAsrUpstreamBaseUrl(event.target.value)}
            disabled={busy}
          />
        </Field>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 12 }}>
          <Field label="自定义内网 ASR Key（可选）" hint="仅自定义内网 ASR 需要鉴权时填写">
            <div style={{ display: "flex", gap: 8 }}>
              <input
                type={showUpstreamKey ? "text" : "password"}
                placeholder="留空表示无密钥"
                value={asrUpstreamApiKey}
                onChange={event => setAsrUpstreamApiKey(event.target.value)}
                disabled={busy}
                style={{ flex: 1, minWidth: 0 }}
              />
              <Button type="button" variant="secondary" size="sm" onClick={() => setShowUpstreamKey(v => !v)}>
                {showUpstreamKey ? "隐藏" : "显示"}
              </Button>
            </div>
          </Field>

          <Field label="默认 ASR 模型名（可选）" hint="客户端传 whisper-1 或留空时自动替换；使用本机受管 ASR 时自动识别">
            <input
              type="text"
              placeholder={asrStatus.local_asr.model || "例如 Qwen3-ASR-1.7B"}
              value={asrDefaultModel}
              onChange={event => setAsrDefaultModel(event.target.value)}
              disabled={busy}
            />
          </Field>
        </div>

        {saveError ? <ErrorState message={saveError} /> : null}
        {notice ? <p className="card-footer-note">{notice}</p> : null}

        <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          <Button type="submit" variant="primary" disabled={busy}>
            保存 ASR 配置
          </Button>
          <Button type="button" variant="secondary" disabled={testing} onClick={() => void runAsrTest()}>
            {testing ? "测试中…" : "测试 ASR 连通性"}
          </Button>
          <Button type="button" variant="secondary" onClick={() => void copyField("外部实时语音接入提示词", realtimePrompt)}>
            复制外部接入提示词
          </Button>
          <Button type="button" variant="secondary" onClick={() => setShowPrompt(v => !v)}>
            {showPrompt ? "收起接入提示词" : "查看接入提示词"}
          </Button>
        </div>
      </form>

      {testError ? <ErrorState message={testError} /> : null}

      {testResult ? (
        <div
          style={{
            display: "grid",
            gap: 8,
            marginTop: 14,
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
              {testResult.model ? ` · 模型 ${testResult.model}` : ""}
            </span>
          </div>
          <div style={{ fontSize: 13 }}>{testResult.detail}</div>
          <div className="field-hint" style={{ wordBreak: "break-all" }}>
            目标地址：{testResult.target_url}
          </div>
        </div>
      ) : null}

      {showPrompt ? (
        <div style={{ display: "grid", gap: 8, marginTop: 14 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span className="field-hint">外部软件接入实时滚动语音转写提示词（已自动填入当前地址与密钥）</span>
            <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("接入提示词", realtimePrompt)}>
              复制全部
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
              whiteSpace: "pre-wrap",
              wordBreak: "break-word",
              maxHeight: 360,
              overflowY: "auto",
            }}
          >
            {realtimePrompt}
          </pre>
        </div>
      ) : null}

      <div style={{ display: "grid", gap: 8, marginTop: 14 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span className="field-hint">外网 curl 测试示例（OpenAI 兼容语音转写）</span>
          <Button type="button" variant="secondary" size="sm" onClick={() => void copyField("curl ASR 测试命令", curlAsrCmd)}>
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
          {curlAsrCmd}
        </pre>
      </div>
    </Card>
  );
}
