import { DownloadLinks, JasnaDownload } from "./jasna-download";
import { useEffect, useState } from "react";
import { API_PATHS, ApiError, apiFetch } from "../../lib/api";
import { errorMessage, formatBytes } from "../../lib/format";
import type { FileManagerDirectoryResponse, FileManagerEntry } from "../../lib/types";
import type { JasnaTaskSummary } from "./jasna-config";
import type { RepairProgress } from "./jasna-progress";
import type { Entry } from "./jasna-queue";
import { Icon } from "../ui/icon";

type SavedFile = FileManagerEntry & { absolute: string };

async function readFiles(signal: AbortSignal) {
  const api = API_PATHS.fileManager;
  const settings = await apiFetch<{ home_dir: string; resolved_roots: string[] }>(api + "/settings", { signal });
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
      (e) => e.type === "file" && e.name !== ".upload" && !/^(input|output)_[0-9a-f]{12}\.[^.]+$/i.test(e.name),
    )
    .map((e) => ({ ...e, absolute: roots[root] + "/" + e.path }))
    .sort((a, b) => b.modified - a.modified);
}

type ResultFile = { path: string; id?: string; url?: string };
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
    if (paired || task) group.results.push({ path, id: task?.id, url: file.download_url });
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

export function FileDownloads({ group }: { group?: FileGroup }) {
  const [selection, setSelection] = useState("");
  if (!group) return null;
  const { file, results } = group;
  const result = results.find((r) => r.path === selection) ?? results[0];
  const image = file && /\.(jpg|jpeg|png|webp|bmp|gif|avif|tiff?)$/i.test(file.name);
  return (
    <>
      {results.length > 1 && (
        <select
          className="js-result-select"
          aria-label="修复版本"
          value={result.path}
          onChange={(e) => setSelection(e.target.value)}
        >
          {results.map((r) => (
            <option key={r.path} value={r.path}>
              {r.path.split("/").pop()}
            </option>
          ))}
        </select>
      )}
      <div className="js-downloads">
        {file?.download_url && (
          <a className="js-download" download href={file.download_url}>
            <Icon name="download" />
            {image ? "下载原始图片" : "下载原始视频"}
          </a>
        )}
        {result && <JasnaDownload id={result.id} url={result.url} filename={result.path} />}
      </div>
      <DownloadLinks key={result?.path ?? file?.absolute} original={file?.absolute} result={result} />
    </>
  );
}

export function useJasnaLibrary(entries: Entry[], tasks: JasnaTaskSummary[]) {
  const [files, setFiles] = useState<SavedFile[]>([]);
  const [error, setError] = useState("");
  const [revision, refresh] = useState(0);
  const uploads = entries.map((e) => e.input).join("\n");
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
  }, [revision, uploads, latest]);
  const queued = entries.flatMap((e) => (e.input ? [e.input] : []));
  const groups = groupFiles(files, tasks, queued);
  const saved = [...groups].filter(([path]) => !queued.includes(path));
  return { groups, saved, error, refresh, files };
}

export function JasnaLibrary({
  library,
  tasks,
  progress,
  history,
  enqueue,
}: {
  library: ReturnType<typeof useJasnaLibrary>;
  tasks: JasnaTaskSummary[];
  progress?: RepairProgress;
  history: (id: string) => void;
  enqueue: (entry: Entry) => void;
}) {
  const { saved, error, refresh, files } = library;
  return (
    <section className="js-library">
      <div className="js-line">
        <strong>~/jasna/file/</strong>
        <button onClick={() => refresh((n) => n + 1)}>刷新</button>
      </div>
      {error && <small role="alert">{error}</small>}
      {saved.map(([path, group]) => {
        const f = group.file ?? files.find((file) => file.absolute === path);
        if (!f) return null;
        const task = tasks.find((t) => t.input === f.absolute);
        const active = task?.status === "running";
        const repair = progress?.taskId === task?.id ? progress : undefined;
        const result = group.results.length > 0;
        const image = /\.(jpg|jpeg|png|webp|bmp|gif|avif|tiff?)$/i.test(f.name);
        return (
          <div
            className="js-item"
            key={f.absolute}
            data-stage={active ? "running" : result ? "completed" : undefined}
          >
            <strong title={f.absolute}>{f.name}</strong>
            <div className="js-line js-file-meta">
              <span>{active ? repair?.label || "修复中" : result ? "修复完成" : "已保存"}</span>
              <small>
                {formatBytes(f.size)} ·{" "}
                {new Date(f.modified * 1000).toLocaleString("zh-CN", {
                  month: "numeric",
                  day: "numeric",
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </small>
            </div>
            {active && (
              <div className="js-line js-meter js-repair">
                <span>修复</span>
                <progress aria-label={f.name + " 修复进度"} max={100} value={repair?.percent} />
                <output>{repair ? repair.percent + "%" : "…"}</output>
              </div>
            )}
            <div className="js-line">
              {task && <button onClick={() => history(task.id)}>日志</button>}
              {!active && (
                <button
                  onClick={() =>
                    enqueue({
                      input: f.absolute,
                      loaded: f.size,
                      file: {
                        name: f.name,
                        size: f.size,
                        lastModified: f.modified * 1000,
                        webkitRelativePath: "",
                        type: image ? "image/*" : "video/*",
                      },
                    })
                  }
                >
                  加入队列
                </button>
              )}
            </div>
            <FileDownloads group={group} />
          </div>
        );
      })}
    </section>
  );
}
