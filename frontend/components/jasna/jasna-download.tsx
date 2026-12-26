import { useState } from "react";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { Icon } from "../ui/icon";

export type ResultFile = { path: string; id?: string };

export function issueLink({ id, path }: ResultFile, lan = false) {
  return apiFetch<{ path: string; lan_origin?: string }>(API_PATHS.jasna + "/download-links", {
    method: "POST",
    body: jsonBody({ ...(id ? { task_id: id } : { path }), lan }),
  });
}

export function JasnaDownload({
  id,
  filename,
  onCopied,
}: {
  id?: string;
  filename: string;
  onCopied?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [manual, setManual] = useState("");
  const [fallback, setFallback] = useState("");

  async function issue(action: "copy" | "lan" | "copy-lan") {
    setBusy(true);
    setMessage("");
    setManual("");
    setFallback("");
    // 在用户点击时同步打开页面，避免签发请求耗尽浏览器的用户激活时间。
    const tab = action === "lan" ? window.open("about:blank", "_blank") : null;
    try {
      if (tab) {
        tab.opener = null;
        tab.document.title = "Jasna 内网下载";
        tab.document.body.textContent = "正在获取内网下载链接…";
      }
      const lan = action !== "copy";
      const link = await issueLink({ id, path: filename }, lan);
      if (lan && !link.lan_origin) throw new Error("未取得内网地址，请复制修复直链");
      const href = new URL(link.path, lan ? link.lan_origin : window.location.origin).href;
      if (action === "lan") {
        // 先导航到内网静态页，再在同源页面下载，避免从 HTTPS 直接下载 HTTP 文件。
        const asset = new URL("./lan-download.html", import.meta.url);
        const landing = new URL(asset.pathname, link.lan_origin);
        landing.hash = link.path;
        setFallback(landing.href);
        setMessage(tab && !tab.closed ? "如未自动打开，" : "下载窗口未打开，");
        if (tab && !tab.closed) tab.location.replace(landing.href);
      } else {
        const label = lan ? "内网" : "修复";
        const copied = await copyToClipboard(href);
        if (copied) onCopied?.();
        else setManual(href);
        setMessage(copied ? label + "直链已复制" : "请手动复制" + label + "直链");
      }
    } catch (err) {
      tab?.close();
      setMessage(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="js-result-actions">
      <div className="js-downloads">
        <button
          className="js-download js-result-download"
          disabled={busy}
          title="复制修复直链"
          onClick={() => void issue("copy")}
        >
          <Icon name="download" /> 下载
        </button>
        <button
          className="js-download"
          disabled={busy}
          onClick={() => void issue("lan")}
          title="在办公室网络直连服务器下载成片"
        >
          <Icon name="download" />
          内网下载
        </button>
      </div>
      <div className="js-direct">
        <div>
          <button disabled={busy} onClick={() => void issue("copy-lan")}>
            复制内网直链
          </button>
        </div>
        <small>内网下载仅限局域网。直链长期有效，请勿分享。</small>
        {message && (
          <small role="status">
            {message}
            {fallback && (
              <a href={fallback} target="_blank" rel="noopener noreferrer">
                点击打开内网下载页
              </a>
            )}
          </small>
        )}
        {manual && (
          <input readOnly aria-label="下载直链" value={manual} onFocus={(e) => e.currentTarget.select()} />
        )}
      </div>
    </div>
  );
}
