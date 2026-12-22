import { JasnaDownload } from "./jasna-download";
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

export function JasnaLibrary({
  entries,
  tasks,
  progress,
  history,
  enqueue,
}: {
  entries: Entry[];
  tasks: JasnaTaskSummary[];
  progress?: RepairProgress;
  history: (id: string) => void;
  enqueue: (entry: Entry) => void;
}) {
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
  const saved = files.filter((f) => !entries.some((e) => e.input === f.absolute));
  return (
    <section className="js-library">
      <div className="js-line">
        <strong>~/jasna/file/</strong>
        <button onClick={() => refresh((n) => n + 1)}>刷新</button>
      </div>
      {error && <small role="alert">{error}</small>}
      {saved.map((f) => {
        const task = tasks.find((t) => t.input === f.absolute);
        const active = task?.status === "running";
        const repair = progress?.taskId === task?.id ? progress : undefined;
        const result = tasks.find((t) => t.output === f.absolute && t.downloadable);
        // 文件也可作为下一次修复的输入，成片卡片始终下载自身对应的版本。
        const download = result ?? (task?.downloadable ? task : undefined);
        const image = /\.(jpg|jpeg|png|webp|bmp|gif|avif|tiff?)$/i.test(f.name);
        return (
          <div
            className="js-item"
            key={f.absolute}
            data-stage={active ? "running" : result ? "completed" : undefined}
          >
            <strong title={f.absolute}>{f.name}</strong>
            <div className="js-line js-file-meta">
              <span>{active ? repair?.label || "修复中" : result ? "修复结果" : "已保存"}</span>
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
              {!result && (
                <a className="js-download" download href={f.download_url}>
                  <Icon name="download" />
                  下载原文件
                </a>
              )}
            </div>
            {download && <JasnaDownload id={download.id} filename={download.output || f.name} />}
          </div>
        );
      })}
    </section>
  );
}
