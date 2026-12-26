import { useState } from "react";
import { copyWhenReady } from "../../lib/clipboard";
import { errorMessage } from "../../lib/format";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";

export type ResultFile = { path: string; id?: string };

export async function issueLanLink({ id, path }: ResultFile) {
  const link = await apiFetch<{ path: string; lan_origin?: string }>(API_PATHS.jasna + "/download-links", {
    method: "POST",
    body: jsonBody({ ...(id ? { task_id: id } : { path }), lan: true }),
  });
  if (!link.lan_origin) throw new Error("未取得内网地址，请稍后重试");
  return new URL(link.path, link.lan_origin).href;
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
      const link = issueLanLink({ id, path: filename });
      if (await copyWhenReady(link)) {
        if (onCopied) onCopied();
        else setMessage("内网直链已复制");
      } else {
        setManual(await link);
        setMessage("请手动复制内网直链");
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
          title="直链仅限局域网使用，长期有效，请勿分享"
          onClick={copyLink}
        >
          {busy ? "复制中…" : "复制内网直链"}
        </button>
      </div>
      <div className="js-direct">
        {message && <small role="status">{message}</small>}
        {manual && (
          <input readOnly aria-label="内网直链" value={manual} onFocus={(e) => e.currentTarget.select()} />
        )}
      </div>
    </div>
  );
}
