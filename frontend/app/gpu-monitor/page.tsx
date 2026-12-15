"use client";

import { useEffect, useState } from "react";
import { AppShell } from "../../components/layout/app-shell";

const DEFAULT_EMBED_URL =
  "/gpu-monitor/proxy/d/QGG3e8J4k/gpu-monitor?orgId=1&refresh=5s&from=now-15m&to=now&timezone=browser&var-instance=$__all&var-Filters=";

export default function GpuMonitorPage() {
  const [embedUrl, setEmbedUrl] = useState<string>(DEFAULT_EMBED_URL);
  const [reloadNonce, setReloadNonce] = useState<number>(0);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/gpu-monitor/config", { credentials: "same-origin" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { embed_url?: string } | null) => {
        if (cancelled || !data?.embed_url) return;
        setEmbedUrl(data.embed_url);
      })
      .catch(() => {
        // 保持默认代理地址
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <AppShell contentClassName="t3code-page">
      <div className="t3code-workspace">
        <div className="t3code-toolbar">
          <div className="t3code-tabs">
            <span className="t3code-tab is-active">集群 GPU 监控（Grafana 内网代理）</span>
          </div>
          <div className="t3code-actions">
            <button
              type="button"
              className="t3code-action-btn"
              onClick={() => setReloadNonce((n) => n + 1)}
              title="刷新 Grafana 看板"
            >
              刷新
            </button>
            <a
              className="t3code-action-btn"
              href={embedUrl}
              target="_blank"
              rel="noopener noreferrer"
              title="在新标签页独立打开集群 GPU 监控"
            >
              新标签页打开
            </a>
          </div>
        </div>
        <div className="t3code-frames">
          <iframe
            key={`${embedUrl}-${reloadNonce}`}
            className="t3code-frame is-active"
            title="集群 GPU 监控（Grafana）"
            src={embedUrl}
            allow="clipboard-read; clipboard-write; fullscreen"
          />
        </div>
      </div>
    </AppShell>
  );
}
