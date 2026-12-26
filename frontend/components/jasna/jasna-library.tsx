import { copyWhenReady } from "../../lib/clipboard";
import { JasnaDownload, issueLink, type ResultFile } from "./jasna-download";
import { useEffect, useState } from "react";
import { API_PATHS, ApiError, apiFetch, jsonBody } from "../../lib/api";
import { errorMessage, formatBytes } from "../../lib/format";
import type { FileManagerDirectoryResponse, FileManagerEntry } from "../../lib/types";
import type { JasnaTaskSummary, QueuedFile } from "./jasna-config";

type SavedFile = FileManagerEntry & { absolute: string };

async function readFiles(signal: AbortSignal) {
  const api = API_PATHS.fileManager;
  const settings = await apiFetch<{ home_dir: string; resolved_roots: string[] }>(api + "/settings", {
    signal,
  });
  const base = settings.home_dir + "/jasna/file";
  const roots = settings.resolved_roots.map((path) => path.replace(/\/$/, ""));
  const root = roots.findIndex((path) => base === path || base.startsWith(path + "/"));
  if (root < 0) throw new Error("文件管理的可访问目录未包含 ~/jasna/file/");
  async function list(path: string) {
    const params = new URLSearchParams({ root: String(root), path, refresh: "true" });
    try {
      const data = await apiFetch<FileManagerDirectoryResponse>(api + "/directory?" + params, { signal });
      return data.entries.filter((e) => !e.symlink);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) return [];
      throw err;
    }
  }
  const files = await list(base.slice(roots[root].length + 1));
  // 只展开上传生成的编号目录，避免进入模型的缓存及中间帧目录。
  const folders = files.filter((e) => e.type === "directory" && /^[a-f0-9]{32}$/.test(e.name));
  for (let i = 0; i < folders.length; i += 4) {
    const group = await Promise.all(folders.slice(i, i + 4).map((e) => list(e.path)));
    files.push(...group.flat());
  }
  return files
    .filter(
      (e) =>
        e.type === "file" && e.name !== ".upload" && !/^(input|output)_[0-9a-f]{12}\.[^.]+$/i.test(e.name),
    )
    .map((e) => ({ ...e, absolute: roots[root] + "/" + e.path }))
    .sort((a, b) => b.modified - a.modified);
}

type FileGroup = { file?: SavedFile; results: ResultFile[] };

function groupFiles(files: SavedFile[], tasks: JasnaTaskSummary[], queued: string[]) {
  const paths = new Set(files.map((f) => f.absolute));
  const normalizeExt = (path: string) => path.replace(/\.[^./]+$/, (ext) => ext.toLowerCase());
  const names = new Map(files.map((f) => [normalizeExt(f.absolute), f.absolute]));
  const groups = new Map<string, FileGroup>();
  const inputs = new Set([...paths, ...queued]);
  const completed = tasks.filter((t) => t.downloadable && t.output);
  const outputs = new Map(completed.map((t) => [t.output, t]));
  for (const file of files) {
    const path = file.absolute;
    const task = outputs.get(path);
    // 有任务记录时以实际路径为准。历史记录清理后，只在同目录匹配默认后缀。
    const match = path.match(/^(.+)_out(?:_\d+)?(\.[^./]+)$/i);
    const source = task?.input ?? (match && names.get(normalizeExt(match[1] + match[2])));
    const paired = source && inputs.has(source) && source !== path && !outputs.has(source);
    const key = paired ? source : path;
    const group: FileGroup = groups.get(key) ?? { results: [] };
    groups.set(key, group);
    if (paired || task || (match && !source)) group.results.push({ path, id: task?.id });
    else group.file = file;
  }
  // 自定义输出目录可能在文件列表之外，仍可通过任务下载。
  for (const task of completed) {
    if (!inputs.has(task.input) || paths.has(task.output) || task.input === task.output) continue;
    if (
      paths.has(task.input) &&
      task.input.slice(0, task.input.lastIndexOf("/")) === task.output.slice(0, task.output.lastIndexOf("/"))
    )
      continue;
    const group: FileGroup = groups.get(task.input) ?? { results: [] };
    group.results.push({ path: task.output, id: task.id });
    groups.set(task.input, group);
  }
  return groups;
}

async function collectLinks(results: ResultFile[]) {
  const links: string[] = [];
  for (let i = 0; i < results.length; i += 4) {
    const batch = await Promise.all(results.slice(i, i + 4).map((result) => issueLink(result)));
    links.push(...batch.map((link) => new URL(link.path, window.location.origin).href));
  }
  return links.join("\n");
}

export function useJasnaLibrary(uploadRevision: number, tasks: JasnaTaskSummary[], queue: QueuedFile[]) {
  const [files, setFiles] = useState<SavedFile[]>([]);
  const [error, setError] = useState("");
  const [revision, refresh] = useState(0);
  const latest = tasks[0]?.id + "/" + tasks[0]?.status;
  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      try {
        const result = await readFiles(controller.signal);
        if (!controller.signal.aborted) {
          setFiles(result);
          setError("");
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(errorMessage(err));
      }
    };
    void load();
    const update = () => {
      if (!document.hidden) refresh((n) => n + 1);
    };
    window.addEventListener("focus", update);
    const timer = window.setInterval(update, 30000);
    return () => {
      controller.abort();
      window.removeEventListener("focus", update);
      window.clearInterval(timer);
    };
  }, [revision, uploadRevision, latest]);
  const queued = [
    ...tasks.filter((t) => t.status === "running").map((t) => t.input),
    ...queue.map((q) => q.input),
  ];
  const groups = groupFiles(files, tasks, queued);
  const saved = [...groups].filter(([path]) => !queued.includes(path));
  return { groups, saved, error, refresh, files };
}

export type Library = ReturnType<typeof useJasnaLibrary>;

export function JasnaLibrary({
  library,
  tasks,
  selected,
  setSelection,
  history,
  report,
  children,
  uploadCount,
}: {
  children: React.ReactNode;
  uploadCount: number;
  library: Library;
  tasks: JasnaTaskSummary[];
  selected: string[];
  setSelection: (paths: string[]) => void;
  history: (id: string) => void;
  report: (message: string) => void;
}) {
  const { saved, files, error, refresh } = library;
  const [busy, setBusy] = useState("");
  const [versions, setVersions] = useState<Record<string, string>>({});
  const [copied, setCopied] = useState(new Set<string>());
  const [message, setMessage] = useState("");
  const [manual, setManual] = useState("");
  const allSelected = saved.length > 0 && selected.length === saved.length;
  const current = (path: string, group: FileGroup) =>
    group.results.find((r) => r.path === versions[path]) ?? group.results[0];
  const chosen = saved.filter(([path]) => selected.includes(path));
  const results = chosen.map(([path, group]) => current(path, group)).filter(Boolean);
  function markCopied(items: ResultFile[]) {
    setCopied((old) => new Set([...old, ...items.map((r) => r.id ?? r.path)]));
  }
  async function download() {
    setBusy("copy");
    setMessage("");
    setManual("");
    try {
      const content = collectLinks(results);
      const success = await copyWhenReady(content);
      const links = await content;
      if (success) markCopied(results);
      else setManual(links);
      const skipped = chosen.length - results.length;
      setMessage(
        (success ? "已复制" : "请手动复制") +
          " " +
          results.length +
          " 条修复直链" +
          (skipped ? "，跳过 " + skipped + " 项未生成成片的文件" : ""),
      );
    } catch (err) {
      setMessage("复制失败，" + errorMessage(err));
    } finally {
      setBusy("");
    }
  }

  // 仅删除列表目录中的原片和全部成片，保留外部自定义输出。
  async function remove(rows: Library["saved"]) {
    const listed = new Set(files.map((file) => file.absolute));
    const paths = [
      ...new Set(rows.flatMap(([path, group]) => [path, ...group.results.map((r) => r.path)])),
    ].filter((path) => listed.has(path));
    const names = paths.map((p) => p.split("/").pop()).join("\n");
    if (!window.confirm("将从服务器永久删除以下 " + paths.length + " 个文件，无法恢复：\n\n" + names)) return;
    setBusy("delete");
    setManual("");
    setMessage("");
    report("");
    let deleted = 0;
    try {
      while (deleted < paths.length) {
        const batch = paths.slice(deleted, deleted + 200);
        await apiFetch(API_PATHS.jasna + "/files/delete", {
          method: "POST",
          body: jsonBody({ paths: batch }),
        });
        deleted += batch.length;
      }
      setSelection(selected.filter((s) => !rows.some(([path]) => path === s)));
      setMessage("已删除 " + deleted + " 个文件");
    } catch (err) {
      report("已删除 " + deleted + " 个文件，后续删除失败，" + errorMessage(err));
    } finally {
      setBusy("");
      refresh((n) => n + 1);
    }
  }
  return (
    <>
      <div className="js-line js-section-title js-library-tools">
        <strong title="~/jasna/file/">
          普通文件 <b>{saved.length + uploadCount}</b>
        </strong>
        <button
          disabled={!saved.length || !!busy}
          onClick={() => setSelection(allSelected ? [] : saved.map(([path]) => path))}
        >
          {allSelected ? "取消全选" : "全选"}
        </button>
        <button onClick={() => refresh((n) => n + 1)}>刷新</button>
        <button
          disabled={!results.length || !!busy}
          title="复制所选文件的修复直链，每行一条"
          onClick={download}
        >
          {busy === "copy" ? "复制中…" : "下载"}
        </button>
        <button disabled={!chosen.length || !!busy} onClick={() => void remove(chosen)}>
          {busy === "delete" ? "删除中…" : "删除"}
        </button>
      </div>
      {message && <small role="status">{message}</small>}
      {manual && (
        <textarea readOnly aria-label="修复直链" value={manual} onFocus={(e) => e.currentTarget.select()} />
      )}
      {children}
      <section className="js-library">
        {error && <small role="alert">{error}</small>}
        {saved.map(([path, group]) => {
          const file = group.file ?? files.find((f) => f.absolute === path);
          if (!file) return null;
          const result = current(path, group);
          const task = tasks.find((t) => t.input === path || t.id === result?.id);
          const checked = selected.includes(path);
          const failed = task?.status === "failed" || task?.status === "stopped";
          return (
            <div
              key={path}
              className="js-item"
              data-selected={checked}
              data-stage={failed ? "failed" : group.results.length ? "completed" : undefined}
            >
              <div className="js-line js-file-head">
                <label className="js-pick" title={path}>
                  <input
                    type="checkbox"
                    disabled={!!busy}
                    checked={checked}
                    onChange={() =>
                      setSelection(checked ? selected.filter((s) => s !== path) : [...selected, path])
                    }
                  />
                  <strong>{file.name}</strong>
                </label>
                <button
                  title="从服务器删除原片和成片"
                  disabled={!!busy}
                  onClick={() => void remove([[path, group]])}
                >
                  删除
                </button>
              </div>
              <div className="js-line js-file-meta">
                <span className="js-stage">
                  {failed
                    ? task.status === "failed"
                      ? "修复失败"
                      : "已停止"
                    : group.results.length
                      ? "修复完成"
                      : "已上传"}
                </span>
                <small>
                  {formatBytes(file.size)} ·{" "}
                  {new Date(file.modified * 1000).toLocaleString("zh-CN", {
                    month: "numeric",
                    day: "numeric",
                    hour: "2-digit",
                    minute: "2-digit",
                  })}
                </small>
                {task && <button onClick={() => history(task.id)}>日志</button>}
              </div>
              {group.results.length > 1 && (
                <select
                  className="js-result-select"
                  aria-label="修复版本"
                  value={result.path}
                  disabled={!!busy}
                  onChange={(e) => setVersions({ ...versions, [path]: e.target.value })}
                >
                  {group.results.map((r) => (
                    <option key={r.path} value={r.path}>
                      {r.path.split("/").pop()}
                    </option>
                  ))}
                </select>
              )}
              {result && (
                <JasnaDownload
                  key={result.path}
                  id={result.id}
                  filename={result.path}
                  onCopied={() => markCopied([result])}
                />
              )}
              {result && copied.has(result.id ?? result.path) && <small>直链已复制</small>}
            </div>
          );
        })}
      </section>
    </>
  );
}
