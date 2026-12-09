"use client";

import { useEffect, useId, useRef, useState } from "react";
import { API_PATHS, apiFetch, encodePath, jsonBody, uploadFile } from "../../lib/api";
import { errorMessage, formatDate } from "../../lib/format";
import type { AiSettings, AsrInfo, AsrRecord, CustomService } from "../../lib/types";
import { Badge, Button, Card, CardHeader, EmptyState, ErrorState, Field, LoadingState, PageHeader, ProgressBar } from "../ui/primitives";

interface UploadState { id: string; name: string; progress: number; status: string; detail: string; }
/** 单条转写历史的展开文本状态：mode 区分全文与提炼结果。 */
interface RecordTextState { mode: "text" | "extraction"; text: string; expanded: boolean; loading: boolean; }

export function AsrPanel() {
  const [info, setInfo] = useState<AsrInfo | null>(null);
  const [defaultService, setDefaultService] = useState<CustomService | null>(null);
  const [records, setRecords] = useState<AsrRecord[]>([]);
  const [aiModel, setAiModel] = useState("");
  const [prompt, setPrompt] = useState("");
  const [status, setStatus] = useState("");
  const [recordTexts, setRecordTexts] = useState<Record<string, RecordTextState>>({});
  const [uploads, setUploads] = useState<UploadState[]>([]);
  const [error, setError] = useState("");
  const [startingAsr, setStartingAsr] = useState(false);
  const [douyinText, setDouyinText] = useState("");
  const [submittingDouyin, setSubmittingDouyin] = useState(false);
  const fileInputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);

  async function load() {
    try {
      const [asrResult, historyResult, extractionResult, aiResult, serviceResult] = await Promise.allSettled([
        apiFetch<AsrInfo>(`${API_PATHS.llama}/asr`),
        apiFetch<{ records: AsrRecord[] }>(`${API_PATHS.llama}/asr/history`),
        apiFetch<{ prompt: string }>(`${API_PATHS.llama}/asr/extraction-settings`),
        apiFetch<AiSettings>(API_PATHS.aiSettings),
        apiFetch<{ services: CustomService[] }>(`${API_PATHS.llama}/custom-services`),
      ]);
      setInfo(asrResult.status === "fulfilled" ? asrResult.value : null);
      setRecords(historyResult.status === "fulfilled" ? historyResult.value.records || [] : []);
      setPrompt(extractionResult.status === "fulfilled" ? extractionResult.value.prompt || "" : "");
      if (aiResult.status === "fulfilled") {
        const activeConfig = aiResult.value.ai_configs.find(config => config.id === aiResult.value.active_ai_config_id) || aiResult.value.ai_configs[0];
        setAiModel(activeConfig?.model ? `${activeConfig.model}（${activeConfig.name}）` : "");
      }
      if (serviceResult.status === "fulfilled") {
        const services = serviceResult.value.services || [];
        setDefaultService(
          services.find(service => service.service_category === "asr" && /qwen3[-_ ]?asr/i.test(service.name || "")) ||
          services.find(service => service.service_category === "asr") ||
          null,
        );
      }
      // ASR 服务未启动时 /api/asr 返回 404 是正常状态，不作为页面错误展示。
      const failed = [historyResult, extractionResult, aiResult, serviceResult].find(
        result => result.status === "rejected",
      ) as PromiseRejectedResult | undefined;
      if (failed) {
        setError(errorMessage(failed.reason));
      } else {
        setStatus("");
        setError("");
      }
    } catch (value) { setError(errorMessage(value)); }
  }
  useEffect(() => {
    void load();
    const timer = window.setInterval(() => {
      void apiFetch<{ records: AsrRecord[] }>(`${API_PATHS.llama}/asr/history`).then(data => setRecords(data.records || [])).catch(() => {});
      void apiFetch<AsrInfo>(`${API_PATHS.llama}/asr`).then(setInfo).catch(() => setInfo(null));
    }, 3000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const uploading = uploads.some(item => item.status === "准备上传" || item.status === "正在上传");
    if (!uploading) return;
    const warnBeforeClose = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeClose);
    return () => window.removeEventListener("beforeunload", warnBeforeClose);
  }, [uploads]);

  async function upload(files: FileList | File[] | null) {
    if (!files?.length) return;
    const selected = Array.isArray(files) ? files : Array.from(files);
    for (const file of selected) {
      const id = `${Date.now()}-${file.name}`;
      setUploads(current => [...current, { id, name: file.name, progress: 0, status: "准备上传", detail: `${(file.size / 1024 / 1024).toFixed(1)} MB` }]);
      try {
        await uploadFile(`${API_PATHS.llama}/asr/transcriptions`, file, progress => setUploads(current => current.map(item => item.id === id ? { ...item, progress, status: "正在上传", detail: `${progress}%` } : item)));
        setUploads(current => current.map(item => item.id === id ? { ...item, progress: 100, status: "已接收", detail: "正在等待转写" } : item));
      } catch (value) { setUploads(current => current.map(item => item.id === id ? { ...item, status: "上传失败", detail: errorMessage(value) } : item)); }
    }
    await load();
  }

  async function savePrompt() {
    try {
      await apiFetch(`${API_PATHS.llama}/asr/extraction-settings`, { method: "PUT", body: jsonBody({ prompt }) });
      setStatus("ASR 提炼提示词已保存");
      setError("");
    } catch (value) { setError(errorMessage(value)); }
  }

  async function submitDouyin() {
    setSubmittingDouyin(true);
    setError("");
    try {
      const { record } = await apiFetch<{ record: AsrRecord }>(`${API_PATHS.llama}/asr/transcriptions/douyin`, {
        method: "POST",
        body: jsonBody({ text: douyinText.trim() }),
      });
      setRecords(current => [record, ...current.filter(item => item.id !== record.id)]);
      setDouyinText("");
    } catch (value) {
      setError(errorMessage(value));
    } finally {
      setSubmittingDouyin(false);
    }
  }

  async function startDefaultAsr() {
    if (!defaultService) return;
    setStartingAsr(true);
    setStatus(`正在启动 ${defaultService.name}…`);
    setError("");
    try {
      await apiFetch(`${API_PATHS.llama}/start`, { method: "POST", body: jsonBody({ service_id: defaultService.id }) });
      for (let attempt = 0; attempt < 30; attempt += 1) {
        await new Promise(resolve => window.setTimeout(resolve, 1000));
        try {
          const nextInfo = await apiFetch<AsrInfo>(`${API_PATHS.llama}/asr`);
          setInfo(nextInfo);
          if (nextInfo.ready) {
            setStatus(`${defaultService.name} 已就绪（PID ${nextInfo.pid}）`);
            return;
          }
        } catch {
          // ASR 服务加载模型需要时间，继续等待。
        }
      }
      setStatus(`${defaultService.name} 已启动，服务仍在初始化，可稍后刷新`);
    } catch (value) {
      setError(errorMessage(value));
      setStatus("");
    } finally {
      setStartingAsr(false);
    }
  }

  async function loadRecordText(recordId: string, mode: "text" | "extraction") {
    const current = recordTexts[recordId];
    // 已有同类型内容时直接复用缓存，仅切换为展开。
    if (current && current.mode === mode && current.text && !current.loading) {
      setRecordTexts(prev => ({ ...prev, [recordId]: { ...current, expanded: true } }));
      return;
    }
    setRecordTexts(prev => {
      const existing = prev[recordId];
      const keep = existing && existing.mode === mode;
      return { ...prev, [recordId]: { mode, text: keep ? existing.text : "", expanded: keep ? existing.expanded : false, loading: true } };
    });
    try {
      const data = await apiFetch<{ text: string }>(`${API_PATHS.llama}/asr/history/${encodePath(recordId)}/${mode}`);
      setRecordTexts(prev => ({ ...prev, [recordId]: { mode, text: data.text, expanded: true, loading: false } }));
    } catch (value) {
      // 加载失败时回到折叠状态，保留可重试的空内容。
      setRecordTexts(prev => {
        const existing = prev[recordId];
        if (existing?.mode !== mode) return prev;
        return { ...prev, [recordId]: { ...existing, text: existing.text, expanded: false, loading: false } };
      });
      setError(errorMessage(value));
    }
  }

  function toggleRecordText(recordId: string) {
    const current = recordTexts[recordId];
    if (current?.loading) return; // 加载中忽略重复点击，避免并发请求。
    if (!current || !current.text) {
      void loadRecordText(recordId, "text");
      return;
    }
    setRecordTexts(prev => ({ ...prev, [recordId]: { ...current, expanded: !current.expanded } }));
  }

  async function copyRecordText(record: AsrRecord) {
    const text = recordTexts[record.id]?.text || "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setStatus("已复制当前展开框中的文本");
      setError("");
    } catch {
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      const copied = document.execCommand("copy");
      document.body.removeChild(textarea);
      setStatus(copied ? "已复制当前展开框中的文本" : "复制失败，请在文本框内全选后复制");
      setError(copied ? "" : "复制失败，请在文本框内全选后复制");
    }
  }

  async function extract(recordId: string) {
    try { const data = await apiFetch<{ text: string }>(`${API_PATHS.llama}/asr/history/${encodePath(recordId)}/extraction`, { method: "POST" }); setRecordTexts(current => ({ ...current, [recordId]: { mode: "extraction", text: data.text, expanded: true, loading: false } })); await load(); } catch (value) { setError(errorMessage(value)); }
  }
  async function rename(record: AsrRecord) {
    const name = window.prompt("请输入新的记录名称", record.name || record.filename || "");
    if (!name) return;
    try { await apiFetch(`${API_PATHS.llama}/asr/history/${encodePath(record.id)}`, { method: "PATCH", body: jsonBody({ name }) }); await load(); } catch (value) { setError(errorMessage(value)); }
  }
  async function remove(record: AsrRecord) {
    if (!window.confirm("确定删除这条转写历史吗？")) return;
    try {
      await apiFetch(`${API_PATHS.llama}/asr/history/${encodePath(record.id)}`, { method: "DELETE" });
      setRecordTexts(current => { const next = { ...current }; delete next[record.id]; return next; });
      await load();
    } catch (value) { setError(errorMessage(value)); }
  }

  return <>
    <PageHeader
      kicker="模型管理"
      title="音频转写"
      description="上传音频到受管 ASR 服务，后台切片、转写并保存历史文本。"
      actions={
        <label
          htmlFor={fileInputId}
          className="button button-primary button-md"
          tabIndex={0}
          onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); inputRef.current?.click(); } }}
        >
          上传音频
        </label>
      }
    />
    {/* 不设 accept 限制，避免 iOS/PWA 文件选择器把语音备忘录导出的 .m4a 等文件置灰或误弹相册；改用原生 label 关联避免 PWA 中 JS click() 失效 */}
    <input
      id={fileInputId}
      ref={inputRef}
      className="visually-hidden"
      type="file"
      multiple
      onChange={event => {
        const selected = Array.from(event.target.files ?? []);
        event.target.value = "";
        void upload(selected);
      }}
    />
    {error ? <ErrorState message={error} /> : null}
    {status ? <div className="inline-message"><Badge tone="success">完成</Badge>{status}</div> : null}
    <div className="stack-grid">
      <Card>
        <CardHeader title="ASR 服务" description={`当前由模型管理模块发现的唯一 ASR 实例；提炼模型：${aiModel || "未配置"}`} />
        {info ? <div className="asr-service"><Badge tone={info.ready ? "success" : "warning"}>{info.ready ? "可用" : "初始化中"}</Badge><strong>{info.name}</strong><span>PID {info.pid} · 单段最长 {info.max_chunk_seconds} 秒</span><Button variant="secondary" size="sm" onClick={() => window.open(`${API_PATHS.llama.replace("/api", "")}/asr`, "_blank")}>打开独立页面</Button></div> : defaultService ? (
          <div className="asr-service">
            <Badge tone="warning">未运行</Badge>
            <strong>{defaultService.name}</strong>
            <span>默认注册服务 · GPU {defaultService.gpu_indexes?.length ? defaultService.gpu_indexes.join(", ") : "全部"}</span>
            <Button onClick={() => void startDefaultAsr()} disabled={startingAsr}>{startingAsr ? "默认启动中…" : "默认启动"}</Button>
          </div>
        ) : <LoadingState />}
        <label
          htmlFor={fileInputId}
          className="upload-drop"
          tabIndex={0}
          style={{ cursor: "pointer" }}
          onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); inputRef.current?.click(); } }}
          onDragOver={event => event.preventDefault()}
          onDrop={event => { event.preventDefault(); void upload(Array.from(event.dataTransfer.files)); }}
        ><span className="upload-mark">↑</span><strong>拖入音频，或点击选择文件</strong><small>支持 FFmpeg 可以解码的常见音视频格式，单文件最大 4 GB。iPhone 语音备忘录请先“分享 → 存储到文件”后再选取；上传完成前请勿关闭页面。</small></label>
        <form className="stack-list" onSubmit={event => { event.preventDefault(); void submitDouyin(); }}>
          <Field label="抖音视频">
            <textarea rows={2} maxLength={4096} placeholder="粘贴抖音视频链接或完整分享文案" value={douyinText} onChange={event => setDouyinText(event.target.value)} />
          </Field>
          <div className="row-actions">
            <Button type="submit" disabled={submittingDouyin || !douyinText.trim()}>{submittingDouyin ? "提交中…" : "下载并转写"}</Button>
          </div>
        </form>
        {uploads.length ? <div className="upload-list">{uploads.map(item => <div className="upload-row" key={item.id}><div><strong>{item.name}</strong><span>{item.status} · {item.detail}</span></div><ProgressBar value={item.progress} /></div>)}</div> : null}
      </Card>

      <Card>
        <CardHeader title={`转写历史 · ${records.length}`} description="历史内容保存在本机，列表会每 3 秒更新一次。" />
        {records.length ? (
          <div className="stack-list">{records.map(record => {
            const textState = recordTexts[record.id];
            return (
            <article className="history-row" key={record.id}>
              <div className="history-main">
                <div className="history-title"><strong>{record.name || record.filename || record.id}</strong><Badge tone={record.status === "completed" ? "success" : record.status === "error" ? "error" : "warning"}>{record.status || "unknown"}</Badge></div>
                <span>{formatDate(record.uploaded_at ?? record.created_at)} · {record.progress_detail || ""}</span>
                {record.source_url ? <a href={record.source_url} target="_blank" rel="noreferrer">查看抖音原视频</a> : null}
                {record.progress !== undefined && record.status !== "completed" ? <ProgressBar value={record.progress || 0} /> : null}
                {record.error ? <small className="error-text">{record.error}</small> : null}
              </div>
              <div className="row-actions">
                <Button size="sm" variant="quiet" onClick={() => toggleRecordText(record.id)} aria-expanded={Boolean(textState?.expanded)} disabled={textState?.loading}>{textState?.loading ? "加载中…" : textState?.expanded ? "折叠" : "展开"}</Button>
                {textState?.expanded ? <Button size="sm" variant="quiet" onClick={() => void copyRecordText(record)}>复制</Button> : null}
                {record.status === "completed" ? <><Button size="sm" variant="quiet" onClick={() => void extract(record.id)}>提炼</Button><Button size="sm" variant="quiet" onClick={() => void loadRecordText(record.id, "extraction")}>结果</Button></> : null}
                <Button size="sm" variant="quiet" onClick={() => void rename(record)}>重命名</Button>
                <Button size="sm" variant="danger" onClick={() => void remove(record)}>删除</Button>
              </div>
              {textState?.expanded ? <textarea className="text-preview" value={textState.text} readOnly aria-label={`${record.name || record.filename || record.id}${textState.mode === "text" ? "转写全文" : "提炼结果"}`} /> : null}
            </article>
            );
          })}</div>
        ) : <EmptyState title="还没有转写历史" detail="上传音频或提交抖音视频后，后台结果会显示在这里。" />}
      </Card>

      <Card>
        <CardHeader title="提炼提示词" description="仅用于 ASR 转写结果的信息提炼；接口和模型使用 AI 能力设置中当前启用的配置。" actions={<Button size="sm" onClick={() => void savePrompt()}>保存提示词</Button>} />
        <Field label="System 提示词">
          <textarea className="ai-prompt-editor" rows={10} value={prompt} onChange={event => setPrompt(event.target.value)} />
        </Field>
      </Card>
    </div>
  </>;
}
