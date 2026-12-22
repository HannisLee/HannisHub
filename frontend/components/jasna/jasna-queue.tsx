import { JasnaDownload } from "./jasna-download";
import type { RepairProgress } from "./jasna-progress";
import { JasnaLibrary, useJasnaLibrary, FileDownloads } from "./jasna-library";
import { JasnaPath } from "./jasna-path";
import { useCallback, useEffect, useRef, useState } from "react";
import { API_PATHS } from "../../lib/api";
import { uploadFileInChunks } from "../../lib/file-manager-upload";
import { errorMessage, formatBytes } from "../../lib/format";
import { Icon } from "../ui/icon";
import type { JasnaConfig, JasnaTaskSummary } from "./jasna-config";

export interface Entry {
  file: Pick<File, "name" | "size" | "lastModified" | "webkitRelativePath" | "type">;
  input?: string;
  status?: JasnaTaskSummary["status"] | "uploading";
  task?: string;
  loaded?: number;
  elapsed?: number;
  speed?: number;
  downloadable?: boolean;
  repair?: RepairProgress;
}

const statuses = {
  uploading: "上传中",
  running: "修复中",
  completed: "已完成",
  stopped: "已停止",
  failed: "失败",
};

async function upload(file: File, signal: AbortSignal, onProgress: (loaded: number, reused: number) => void) {
  const result = await uploadFileInChunks({
    rootIndex: 0,
    directory: "",
    relativePath: file.name,
    file,
    overwrite: false,
    initEndpoint: API_PATHS.jasna + "/uploads",
    signal,
    onProgress,
  });
  return result.path;
}

type UpdateQueue = (change: (previous: Entry[]) => Entry[]) => void;

// 上传独立于修复。按文件顺序传输，每个文件仍由分片客户端并发写入。
export function useJasnaUploads(report: (message: string) => void) {
  const [entries, renderEntries] = useState<Entry[]>([]);
  const current = useRef<Entry[]>([]);
  const setEntries: UpdateQueue = useCallback((change) => {
    current.current = change(current.current);
    renderEntries(current.current);
  }, []);
  const patchEntry = useCallback(
    (file: Entry["file"], changes: Partial<Entry>) => {
      setEntries((list) => list.map((entry) => (entry.file === file ? { ...entry, ...changes } : entry)));
    },
    [setEntries],
  );
  const active =
    entries.find((entry) => entry.status === "uploading")?.file ??
    entries.find((entry) => !entry.input && !entry.status)?.file;

  useEffect(() => {
    if (!(active instanceof File)) return;
    const abort = new AbortController();
    const patch = (changes: Partial<Entry>) => {
      if (!abort.signal.aborted) patchEntry(active, changes);
    };
    let loaded = 0;
    let reused = 0;
    let interval: number | undefined;
    const timer = window.setTimeout(async () => {
      const start = performance.now();
      // 每 200 毫秒合并显示一次进度，续传命中的分片不计入本次平均速度。
      const sample = () => {
        const elapsed = (performance.now() - start) / 1000;
        return { loaded, elapsed, speed: (loaded - reused) / Math.max(0.001, elapsed) };
      };
      patch({ status: "uploading", loaded: 0, elapsed: 0, speed: 0 });
      interval = window.setInterval(() => patch(sample()), 200);
      try {
        const input = await upload(active, abort.signal, (bytes, skipped) => {
          loaded = bytes;
          reused = skipped;
        });
        patch({ ...sample(), input, loaded: active.size, status: undefined });
      } catch (error) {
        if (abort.signal.aborted) return;
        patch({ ...sample(), status: "failed" });
        report(active.name + " 上传失败，" + errorMessage(error));
      } finally {
        window.clearInterval(interval);
      }
    }, 0);
    return () => {
      window.clearTimeout(timer);
      window.clearInterval(interval);
      abort.abort();
    };
  }, [active, patchEntry, report]);

  return { entries, setEntries, patchEntry, current };
}

export function localOutput(input: string, config: JasnaConfig) {
  const name = input.slice(input.lastIndexOf("/") + 1);
  const stem = name.replace(/\.[^.]+$/, "");
  const folder = config.output.trim() || input.slice(0, input.lastIndexOf("/"));
  const pattern = config.output_pattern.trim() || "{original}_out";
  if (/[\\/]/.test(pattern)) throw new Error("文件名模板不能包含路径分隔符");
  const extension = name.slice(stem.length);
  const result =
    pattern.replaceAll("{original}", () => stem) + (/\.[a-z0-9]{2,5}$/i.test(pattern) ? "" : extension);
  const filename = result === name ? stem + "_out" + extension : result;
  return folder.replace(/\/$/, "") + "/" + filename;
}

function clockText(seconds: number) {
  const whole = Math.floor(seconds);
  const parts = [Math.floor(whole / 60) % 60, whole % 60];
  if (whole >= 3600) parts.unshift(Math.floor(whole / 3600));
  return parts.map((value) => String(value).padStart(2, "0")).join(":");
}

function UploadStats({ entry }: { entry: Entry }) {
  const { speed = 0, elapsed = 0, loaded = 0, file } = entry;
  const eta =
    entry.status === "uploading" && speed > 0 && loaded < file.size
      ? Math.ceil((file.size - loaded) / speed)
      : null;
  return (
    <dl className="js-upload-stats">
      <div>
        <dt>平均速度</dt>
        <dd>{speed ? formatBytes(speed) + "/s" : "—"}</dd>
      </div>
      <div>
        <dt>上传用时</dt>
        <dd>{clockText(elapsed)}</dd>
      </div>
      <div>
        <dt>预计剩余</dt>
        <dd>{entry.input ? "00:00" : eta !== null ? clockText(eta) : "—"}</dd>
      </div>
    </dl>
  );
}

export function JasnaQueue({
  tasks,
  progress,
  entries,
  setEntries,
  config,
  change,
  busy,
  history,
  report,
}: {
  tasks: JasnaTaskSummary[];
  progress?: RepairProgress;
  entries: Entry[];
  setEntries: UpdateQueue;
  config: JasnaConfig;
  change: (key: "input" | "output" | "output_pattern", value: string) => void;
  busy: boolean;
  history: (id?: string) => void;
  report: (s: string) => void;
}) {
  const library = useJasnaLibrary(entries, tasks);
  const picker = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);
  const [server, setServer] = useState(false);
  useEffect(() => {
    folder.current?.setAttribute("webkitdirectory", "");
  }, []);
  function add(files: FileList) {
    const added: Entry[] = [];
    let oversized = 0;
    for (const file of files) {
      if (
        !/^(video|image)\//.test(file.type) &&
        !/\.(mkv|avi|ts|m2ts|mov|mp4|webm|wmv|flv|m4v|jpg|jpeg|png|webp|bmp)$/i.test(file.name)
      )
        continue;
      if (file.size > 20 * 1024 ** 3) {
        oversized++;
        continue;
      }
      if (
        ![...entries, ...added].some(
          (e) =>
            e.file.name === file.name &&
            e.file.size === file.size &&
            e.file.lastModified === file.lastModified &&
            e.file.webkitRelativePath === file.webkitRelativePath,
        )
      )
        added.push({ file });
    }
    report(
      oversized ? `已跳过 ${oversized} 个超过 20 GB 的文件` : !added.length ? "没有可添加的新视频或图片" : "",
    );
    if (added.length) setEntries((previous) => [...previous, ...added]);
  }
  return (
    <aside
      className="js-queue"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        add(e.dataTransfer.files);
      }}
    >
      <div className="js-line">
        <button className="js-primary" onClick={() => picker.current?.click()}>
          <Icon name="folder" />
          添加文件
        </button>
        <button title="添加本地文件夹" onClick={() => folder.current?.click()}>
          <Icon name="folder" />
        </button>
        <input
          hidden
          ref={picker}
          type="file"
          multiple
          accept="video/*,image/*,.mkv,.m2ts"
          onChange={(e) => {
            if (e.target.files) add(e.target.files);
            e.target.value = "";
          }}
        />
        <input
          hidden
          ref={folder}
          type="file"
          multiple
          onChange={(e) => {
            if (e.target.files) add(e.target.files);
            e.target.value = "";
          }}
        />
      </div>
      <div className="js-list">
        {!entries.length && (
          <button className="js-drop" onClick={() => picker.current?.click()}>
            拖放文件到这里
            <br />
            添加后自动上传
            <br />
            单文件最大 20 GB
          </button>
        )}
        {entries.map((entry, i) => {
          const loaded = entry.loaded ?? 0;
          const uploaded = !!entry.input;
          const percent = uploaded ? 100 : Math.min(99, Math.floor((100 * loaded) / Math.max(1, entry.file.size)));
          const uploading = entry.status === "uploading";
          const retry = !uploaded && (entry.status === "stopped" || entry.status === "failed");
          const running = entry.status === "running";
          const stage = uploaded
            ? entry.status
              ? statuses[entry.status]
              : "等待修复"
            : uploading
              ? loaded >= entry.file.size
                ? "确认完整性"
                : "上传中"
              : retry
                ? entry.status === "failed"
                  ? "上传失败"
                  : "已暂停"
                : "等待上传";
          const repair = entry.status === "completed" ? 100 : entry.repair?.percent;
          return (
            <div className="js-item" key={i} data-stage={entry.status}>
              <div className="js-line js-file-head">
                <Icon name={entry.file.type.startsWith("image/") ? "file" : "video"} />
                <button
                  className="js-name"
                  title={entry.input || entry.file.name}
                  onClick={() => entry.task && history(entry.task)}
                >
                  {entry.file.name}
                </button>
                {!uploaded && (
                  <button
                    className="js-transfer"
                    onClick={() =>
                      setEntries((list) =>
                        list.map((e) =>
                          e.file === entry.file ? { ...e, status: retry ? undefined : "stopped" } : e,
                        ),
                      )
                    }
                  >
                    {retry ? (entry.status === "failed" ? "重试" : "继续") : "暂停"}
                  </button>
                )}
                <button
                  disabled={running}
                  title="移除"
                  onClick={() => setEntries((list) => list.filter((e) => e.file !== entry.file))}
                >
                  ×
                </button>
              </div>
              <div className="js-line js-file-meta">
                <span className="js-stage">{running && entry.repair?.label ? entry.repair.label : stage}</span>
                <small>
                  {!uploaded && (loaded ? formatBytes(loaded) : "0 B") + " / "}
                  {formatBytes(entry.file.size)}
                </small>
              </div>
              <div className="js-line js-meter">
                <span>上传</span>
                <progress
                  aria-label={entry.file.name + " 上传进度"}
                  max={entry.file.size || 1}
                  value={uploaded ? entry.file.size || 1 : loaded}
                />
                <output>{percent}%</output>
              </div>
              {uploaded && (
                <div className="js-line js-meter js-repair">
                  <span>修复</span>
                  <progress
                    aria-label={entry.file.name + " 修复进度"}
                    max={100}
                    value={running ? repair : (repair ?? 0)}
                  />
                  <output>{running && repair === undefined ? "…" : (repair ?? 0) + "%"}</output>
                </div>
              )}
              {entry.file instanceof File && <UploadStats entry={entry} />}
              {entry.input && library.groups.has(entry.input) ? (
                <FileDownloads group={library.groups.get(entry.input)} />
              ) : (
                entry.downloadable &&
                entry.task && (
                  <JasnaDownload
                    id={entry.task}
                    filename={tasks.find((t) => t.id === entry.task)?.output || entry.file.name}
                  />
                )
              )}
              {entry.status === "completed" && !entry.downloadable && (
                <small>未检测到可下载的输出文件，请查看日志</small>
              )}
            </div>
          );
        })}
        <JasnaLibrary
          library={library}
          tasks={tasks}
          progress={progress}
          history={history}
          enqueue={(item) =>
            setEntries((list) => (list.some((e) => e.input === item.input) ? list : [...list, item]))
          }
        />
      </div>
      <small>队列中有 {entries.length} 个项目</small>
      {entries.length > 0 && <small>添加后自动上传至 ~/jasna/file/，断线后 24 小时内重新添加原文件可续传。</small>}
      <div className="js-line js-actions">
        <button onClick={() => history()}>历史</button>
        <button onClick={() => setEntries((list) => list.filter((e) => e.status !== "completed"))}>
          ✓ 清除已完成
        </button>
        <button disabled={busy} onClick={() => setEntries(() => [])}>
          清空队列
        </button>
      </div>
      {!entries.length && (
        <>
          <button className="js-link" onClick={() => setServer(!server)}>
            服务器路径 {server ? "−" : "＋"}
          </button>
          {(server || config.input) && (
            <input
              aria-label="服务器路径"
              placeholder="服务器文件或文件夹"
              value={config.input}
              onChange={(e) => change("input", e.target.value)}
            />
          )}
        </>
      )}
      <div className="js-line">
        <strong>输出位置</strong>
        <button aria-pressed={!config.output} onClick={() => change("output", "")}>
          与输入相同
        </button>
      </div>
      <JasnaPath
        label="输出位置"
        placeholder={entries.length ? "~/jasna/file/ 下的原文件目录" : "服务器输出文件或目录"}
        value={config.output}
        onChange={(v) => change("output", v)}
      />
      <strong>默认输出文件名模板</strong>
      <input
        aria-label="默认输出文件名模板"
        value={config.output_pattern}
        onChange={(e) => change("output_pattern", e.target.value)}
      />
    </aside>
  );
}
