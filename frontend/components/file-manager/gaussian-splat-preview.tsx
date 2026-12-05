"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { copyToClipboard } from "../../lib/clipboard";
import { Button } from "../ui/primitives";

/** 3DGS 查看器宿主页面（后端托管 vendor/gaussian-viewer 子仓库） */
const VIEWER_PATH = "/gaussian-viewer/";
/** 与 VS Code 插件 GaussianViewer 注册的自定义编辑器格式一致 */
export const SPLAT_EXTENSIONS = new Set(["ply", "splat", "gsplat"]);

interface ViewerReply {
  type: string;
  requestId?: string;
  success?: boolean;
  error?: string;
  message?: string;
  viewpoint?: unknown;
}

export function gaussianViewerUrl(resourceUrl: string, name: string, size: number): string {
  return `${VIEWER_PATH}?${new URLSearchParams({ src: resourceUrl, name, size: String(size) })}`;
}

/**
 * 文档查看中的 PLY / SPLAT 预览：iframe 内运行 GaussianViewer 插件（SuperSplat 编辑器），
 * 外层操作栏对应插件命令面板中的视角复制 / 载入（环绕等控件在插件自带面板内）。
 */
export function GaussianSplatPreview({ resourceUrl, name, size, expanded, onToggleExpanded }: {
  resourceUrl: string;
  name: string;
  size: number;
  expanded: boolean;
  onToggleExpanded: () => void;
}) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const pending = useRef(new Map<string, (reply: ViewerReply) => void>());
  const [status, setStatus] = useState("");
  const statusTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const viewerUrl = gaussianViewerUrl(resourceUrl, name, size);

  const flash = useCallback((text: string) => {
    setStatus(text);
    if (statusTimer.current) clearTimeout(statusTimer.current);
    statusTimer.current = setTimeout(() => setStatus(""), 3000);
  }, []);
  useEffect(() => () => { if (statusTimer.current) clearTimeout(statusTimer.current); }, []);

  useEffect(() => {
    function handleMessage(event: MessageEvent) {
      if (event.source !== frameRef.current?.contentWindow || event.origin !== window.location.origin) return;
      const data = event.data as { source?: string; message?: ViewerReply } | null;
      if (data?.source !== "hannishub-gaussian-viewer" || !data.message) return;
      const reply = data.message;
      if (reply.requestId && pending.current.has(reply.requestId)) {
        pending.current.get(reply.requestId)?.(reply);
        pending.current.delete(reply.requestId);
      }
    }
    window.addEventListener("message", handleMessage);
    return () => window.removeEventListener("message", handleMessage);
  }, []);

  const send = useCallback((message: Record<string, unknown>) => {
    frameRef.current?.contentWindow?.postMessage({ target: "hannishub-gaussian-viewer", message }, window.location.origin);
  }, []);

  const request = useCallback((message: Record<string, unknown>) => new Promise<ViewerReply>((resolve, reject) => {
    const requestId = `${message.type}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const timer = setTimeout(() => {
      pending.current.delete(requestId);
      reject(new Error("查看器未响应，场景可能仍在加载"));
    }, 5000);
    pending.current.set(requestId, reply => {
      clearTimeout(timer);
      if (reply.success === false) reject(new Error(reply.error || "操作失败"));
      else resolve(reply);
    });
    send({ ...message, requestId });
  }), [send]);

  async function copyViewpoint() {
    try {
      const reply = await request({ type: "viewpoint/get" });
      const payload = { ...(reply.viewpoint as object), createdAt: new Date().toISOString(), sourceFile: name };
      flash(await copyToClipboard(JSON.stringify(payload, null, 2)) ? "视角已复制" : "复制失败");
    } catch (reason) {
      flash(reason instanceof Error ? reason.message : String(reason));
    }
  }

  async function applyViewpoint() {
    let text = "";
    try {
      text = await navigator.clipboard.readText();
    } catch {
      // 非安全上下文或未授权读取剪贴板时，改为手动粘贴
    }
    if (!text.trim().startsWith("{")) text = window.prompt("粘贴视角 JSON（GaussianViewer 复制视角的格式）", "") || "";
    if (!text.trim()) return;
    try {
      const viewpoint = JSON.parse(text);
      await request({ type: "viewpoint/apply", viewpoint, duration: 0 });
      flash("已应用视角");
    } catch (reason) {
      flash(reason instanceof SyntaxError ? "视角 JSON 格式不正确" : reason instanceof Error ? reason.message : String(reason));
    }
  }

  return (
    <div className={`document-pdf-container${expanded ? " is-expanded" : ""}`} role={expanded ? "dialog" : undefined} aria-modal={expanded ? true : undefined} aria-label={expanded ? `${name} 全屏查看` : undefined}>
      <div className="document-pdf-actions document-splat-actions">
        {expanded ? <strong title={name}>{name}</strong> : null}
        {status ? <span className="muted-line" role="status">{status}</span> : <span className="muted-line">GaussianViewer</span>}
        <Button variant="quiet" size="sm" type="button" onClick={copyViewpoint}>复制视角</Button>
        <Button variant="quiet" size="sm" type="button" onClick={applyViewpoint}>应用视角</Button>
        <a className="document-pdf-open" href={viewerUrl} target="_blank" rel="noopener noreferrer">新标签页打开</a>
        <Button variant="secondary" size="sm" type="button" onClick={onToggleExpanded}>{expanded ? "退出全屏" : "全屏查看"}</Button>
      </div>
      {/* 同源 iframe：插件需 WebGL、Worker 与本站受限资源接口的登录态，代码固定在子仓库提交上 */}
      <iframe ref={frameRef} key={viewerUrl} className="document-pdf-preview document-splat-preview" title={`${name} 3D 高斯预览`} src={viewerUrl} allow="fullscreen; clipboard-write" allowFullScreen />
    </div>
  );
}
