import { useState } from "react";
import { copyToClipboard } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { Icon } from "../ui/icon";

export function JasnaDownload({ id, filename, url }: { id?: string; filename: string; url?: string }) {
  const image = /\.(jpg|jpeg|png|webp|bmp|gif|avif|tiff?)$/i.test(filename);
  return (
    <a
      className="js-download js-result-download"
      href={id ? API_PATHS.jasna + "/tasks/" + encodeURIComponent(id) + "/download" : url}
      download
      title={filename.split("/").pop()}
    >
      <Icon name="download" />
      {image ? "下载修复图片" : "下载修复视频"}
    </a>
  );
}

type Target = { path: string; id?: string };

export function DownloadLinks({ original, result }: { original?: string; result?: Target }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [manual, setManual] = useState("");
  async function copy(file: Target, label: string) {
    setBusy(true);
    setMessage("");
    setManual("");
    try {
      const link = await apiFetch<{ path: string }>(API_PATHS.jasna + "/download-links", {
        method: "POST",
        body: jsonBody(file.id ? { task_id: file.id } : { path: file.path }),
      });
      const url = new URL(link.path, window.location.origin).href;
      const copied = await copyToClipboard(url);
      if (!copied) setManual(url);
      setMessage(copied ? label + "直链已复制" : "请手动复制" + label + "直链");
    } catch (err) {
      setMessage(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="js-direct">
      <div>
        {original && (
          <button disabled={busy} onClick={() => void copy({ path: original }, "原片")}>
            复制原片直链
          </button>
        )}
        {result && (
          <button disabled={busy} onClick={() => void copy(result, "修复")}>
            复制修复直链
          </button>
        )}
      </div>
      <small>直链长期有效，文件删除或替换后失效。持链接即可下载，请勿分享。</small>
      {message && <small role="status">{message}</small>}
      {manual && <input readOnly aria-label="下载直链" value={manual} onFocus={(e) => e.currentTarget.select()} />}
    </div>
  );
}
