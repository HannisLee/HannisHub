import { useState } from "react";
import { copyWhenReady } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";

export type ResultFile = { path: string; id?: string };

export async function issueDirectLink({ id, path }: ResultFile) {
  const link = await apiFetch<{ path: string }>(API_PATHS.jasna + "/download-links", {
    method: "POST",
    body: jsonBody(id ? { task_id: id } : { path }),
  });
  return new URL(link.path, window.location.origin).href;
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

  async function copyLink() {
    setBusy(true);
    setMessage("");
    setManual("");
    try {
      const link = issueDirectLink({ id, path: filename });
      if (await copyWhenReady(link)) {
        if (onCopied) onCopied();
        else setMessage("外网直链已复制");
      } else {
        setManual(await link);
        setMessage("请手动复制外网直链");
      }
    } catch (err) {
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
          title="可粘贴到迅雷下载，链接长期有效，请勿分享"
          onClick={copyLink}
        >
          {busy ? "复制中…" : "复制外网直链"}
        </button>
      </div>
      <div className="js-direct">
        {message && <small role="status">{message}</small>}
        {manual && (
          <input readOnly aria-label="外网直链" value={manual} onFocus={(e) => e.currentTarget.select()} />
        )}
      </div>
    </div>
  );
}
