import { useState } from "react";
import { apiFetch, API_PATHS } from "../../lib/api";
import { errorMessage } from "../../lib/format";
import type { FileManagerDirectoryResponse } from "../../lib/types";
import { Icon } from "../ui/icon";

export function JasnaPath({
  label,
  value,
  onChange,
  placeholder,
  extension,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  extension?: string;
}) {
  const [roots, setRoots] = useState<string[]>([]);
  const [dir, setDir] = useState<FileManagerDirectoryResponse>();
  const [error, setError] = useState("");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  async function browse(index = 0, path = "") {
    setOpen(true);
    setBusy(true);
    setError("");
    try {
      if (!roots.length) {
        const result = await apiFetch<{ resolved_roots: string[] }>(API_PATHS.fileManager + "/settings");
        if (!result.resolved_roots.length) throw new Error("请先配置文件管理目录");
        setRoots(result.resolved_roots);
      }
      setDir(
        await apiFetch<FileManagerDirectoryResponse>(
          API_PATHS.fileManager + "/directory?root=" + index + "&path=" + encodeURIComponent(path),
        ),
      );
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  function choose(path: string) {
    if (!dir) return;
    onChange([roots[dir.root_index].replace(/\/$/, ""), path].filter(Boolean).join("/") || "/");
    setOpen(false);
  }
  return (
    <div className="js-line js-path">
      <input
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
      />
      <button title={"选择" + label} onClick={() => void browse()}>
        <Icon name="folder" />
      </button>
      {open && (
        <div className="js-mask" onClick={() => setOpen(false)}>
          <section className="js-drawer" onClick={(e) => e.stopPropagation()}>
            <div className="js-line">
              选择{label}
              <button onClick={() => setOpen(false)}>取消</button>
            </div>
            <select
              aria-label="服务器根目录"
              disabled={busy}
              value={dir?.root_index ?? 0}
              onChange={(e) => void browse(Number(e.target.value))}
            >
              {roots.map((root, i) => (
                <option value={i} key={root}>
                  {root}
                </option>
              ))}
            </select>
            {error && <p>{error}</p>}
            {busy ? (
              <p>读取中…</p>
            ) : (
              dir && (
                <>
                  <p>/{dir.path}</p>
                  <div className="js-line">
                    <button
                      disabled={!dir.path}
                      onClick={() => void browse(dir.root_index, dir.path.split("/").slice(0, -1).join("/"))}
                    >
                      上一级
                    </button>
                    {!extension && <button onClick={() => choose(dir.path)}>选择当前目录</button>}
                  </div>
                  {dir.entries
                    .filter(
                      (e) =>
                        e.type === "directory" ||
                        (e.type === "file" && extension && e.name.toLowerCase().endsWith(extension)),
                    )
                    .map((e) => (
                      <button
                        className="js-entry"
                        key={e.path}
                        onClick={() =>
                          e.type === "directory" ? void browse(dir.root_index, e.path) : choose(e.path)
                        }
                      >
                        <Icon name={e.type === "directory" ? "folder" : "file"} />
                        {e.name}
                      </button>
                    ))}
                </>
              )
            )}
          </section>
        </div>
      )}
    </div>
  );
}
