"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { errorMessage, formatBytes } from "../../lib/format";
import { Badge, Button, Card, CardHeader, EmptyState, ErrorState, Field, PageHeader } from "../ui/primitives";

interface DouyinDownload {
  id: string;
  source_url: string;
  title: string;
  filename: string;
  size: number;
  status: "queued" | "downloading" | "completed" | "error";
  error: string;
}

const STATUS = {
  queued: { label: "排队中", tone: "neutral" },
  downloading: { label: "下载中", tone: "warning" },
  completed: { label: "已完成", tone: "success" },
  error: { label: "失败", tone: "error" },
} as const;

/** 交给浏览器保存，文件名由服务端响应头决定。 */
function saveFile(id: string) {
  const link = document.createElement("a");
  link.href = `${API_PATHS.douyin}/${id}/file`;
  link.download = "";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

export function DouyinPanel() {
  const [text, setText] = useState("");
  const [downloads, setDownloads] = useState<DouyinDownload[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  // 只自动保存本页提交的任务，刷新页面后不重复触发
  const autoSave = useRef(new Set<string>());

  const load = useCallback(async () => {
    try {
      const result = await apiFetch<{ downloads: DouyinDownload[] }>(API_PATHS.douyin);
      setDownloads(result.downloads);
      for (const item of result.downloads) {
        if (item.status === "completed" && autoSave.current.delete(item.id)) saveFile(item.id);
      }
    } catch (reason) {
      setError(errorMessage(reason));
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const active = downloads.some(item => item.status === "queued" || item.status === "downloading");
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => void load(), 1500);
    return () => window.clearInterval(timer);
  }, [active, load]);

  async function submit() {
    if (submitting || !text.trim()) return;
    setSubmitting(true);
    setError("");
    try {
      const { download } = await apiFetch<{ download: DouyinDownload }>(API_PATHS.douyin, {
        method: "POST",
        body: jsonBody({ text: text.trim() }),
      });
      autoSave.current.add(download.id);
      setText("");
      setDownloads(items => [download, ...items]);
    } catch (reason) {
      setError(errorMessage(reason));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <PageHeader kicker="抖音" title="抖音下载" description="粘贴链接，保存最高清晰度的无水印视频。" />
      {error ? <ErrorState message={error} /> : null}
      <div className="stack-grid">
      <Card>
        <form className="stack-form" onSubmit={event => { event.preventDefault(); void submit(); }}>
          <Field label="视频链接">
            <textarea
              rows={3}
              maxLength={4096}
              autoFocus
              placeholder="粘贴抖音视频链接或完整分享文案，按回车下载"
              value={text}
              onChange={event => setText(event.target.value)}
              onKeyDown={event => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  void submit();
                }
              }}
            />
          </Field>
          <div className="row-actions">
            <Button type="submit" disabled={submitting || !text.trim()}>{submitting ? "提交中…" : "下载视频"}</Button>
          </div>
        </form>
      </Card>
      <Card>
        <CardHeader title="最近下载" description="完成后浏览器会自动保存。服务器保留 24 小时，Hub 重启后列表清空。" />
        {downloads.length ? (
          <div className="stack-list">{downloads.map(item => (
            <article className="history-row" key={item.id}>
              <div className="history-main">
                <div className="history-title">
                  <strong>{item.title || item.source_url}</strong>
                  <Badge tone={STATUS[item.status].tone}>{STATUS[item.status].label}</Badge>
                </div>
                <span>{item.error || (item.size ? `${item.status === "downloading" ? "已下载 " : ""}${formatBytes(item.size)}` : "正在获取视频信息")}</span>
                <a href={item.source_url} target="_blank" rel="noreferrer">查看原视频</a>
              </div>
              {item.status === "completed" ? (
                <div className="row-actions"><Button size="sm" variant="secondary" onClick={() => saveFile(item.id)}>保存到本机</Button></div>
              ) : null}
            </article>
          ))}</div>
        ) : <EmptyState title="还没有下载" detail="粘贴一条抖音链接试试。" />}
      </Card>
      </div>
    </>
  );
}
