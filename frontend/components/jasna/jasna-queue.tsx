import type { RepairProgress } from "./jasna-progress";
import { JasnaLibrary, type Library } from "./jasna-library";
import { JasnaPath } from "./jasna-path";
import { useCallback, useEffect, useEffectEvent, useRef, useState } from "react";
import { API_PATHS, apiFetch, jsonBody } from "../../lib/api";
import { uploadFileInChunks } from "../../lib/file-manager-upload";
import { errorMessage, formatBytes } from "../../lib/format";
import { Icon } from "../ui/icon";
import type { JasnaConfig, JasnaTaskSummary, QueuedFile } from "./jasna-config";

export interface Entry {
  file: File;
  status?: "uploading" | "stopped" | "failed";
  submitting?: boolean;
  loaded?: number;
  elapsed?: number;
  speed?: number;
}

async function upload(file: File, signal: AbortSignal, onProgress: (loaded: number, reused: number) => void) {
  return uploadFileInChunks({
    rootIndex: 0,
    directory: "",
    relativePath: file.name,
    file,
    overwrite: false,
    initEndpoint: API_PATHS.jasna + "/uploads",
    signal,
    onProgress,
  });
}

type UpdateQueue = (change: (previous: Entry[]) => Entry[]) => void;

// 按文件顺序上传并提交，修复由服务器独立调度。
export function useJasnaUploads(
  report: (message: string) => void,
  enqueue: (path: string, last: boolean) => Promise<void>,
) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [uploadRevision, setUploadRevision] = useState(0);
  // 上传期间修改配置或打开历史面板不会重启传输，完成时读取最新参数。
  const submit = useEffectEvent((path: string, file: File) =>
    enqueue(path, !entries.some((entry) => entry.file !== file)),
  );
  const patchEntry = useCallback(
    (file: Entry["file"], changes: Partial<Entry>) => {
      setEntries((list) => list.map((entry) => (entry.file === file ? { ...entry, ...changes } : entry)));
    },
    [setEntries],
  );
  const active =
    entries.find((entry) => entry.status === "uploading")?.file ??
    entries.find((entry) => !entry.status)?.file;

  useEffect(() => {
    if (!active) return;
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
        const { path } = await upload(active, abort.signal, (bytes, skipped) => {
          loaded = bytes;
          reused = skipped;
        });
        // 服务器目录接管已上传的文件，释放浏览器对本地大文件的引用。
        if (!abort.signal.aborted) {
          window.clearInterval(interval);
          patch({ ...sample(), submitting: true });
          try {
            await submit(path, active);
          } catch (error) {
            report(active.name + " 已上传，自动入队失败，请从普通文件手动加入队列。" + errorMessage(error));
          }
          setEntries((list) => list.filter((e) => e.file !== active));
          setUploadRevision((n) => n + 1);
        }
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

  return { entries, setEntries, uploadRevision };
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
        <dd>{eta !== null ? clockText(eta) : "—"}</dd>
      </div>
    </dl>
  );
}

export function JasnaQueue({
  diskFree,
  tasks,
  progress,
  entries,
  setEntries,
  config,
  change,
  library,
  queue,
  selected,
  setSelection,
  removeQueued,
  stop,
  history,
  report,
}: {
  diskFree: number | null;
  tasks: JasnaTaskSummary[];
  progress?: RepairProgress;
  entries: Entry[];
  setEntries: UpdateQueue;
  config: JasnaConfig;
  change: (key: "input" | "output" | "output_pattern", value: string) => void;
  library: Library;
  queue: QueuedFile[];
  selected: string[];
  setSelection: (paths: string[]) => void;
  removeQueued: (id: number) => void;
  stop: (id: string) => void;
  history: (id?: string) => void;
  report: (s: string) => void;
}) {
  const running = tasks.find((t) => t.status === "running");
  const count = queue.filter((q) => !q.error).length + (running ? 1 : 0);
  const basename = (path: string) => path.split("/").pop() || path;
  const picker = useRef<HTMLInputElement>(null);
  const [server, setServer] = useState(false);
  // 同名且字节数相同视为同一文件，与服务器端的判断一致。
  const sameFile = (a: File, b: File) => a.name === b.name && a.size === b.size;
  async function add(files: FileList) {
    // 输入框随后会被清空，必须在首次 await 之前取出全部文件。
    const picked: File[] = [];
    let oversized = 0;
    let repeated = 0;
    for (const file of files) {
      if (
        !/^(video|image)\//.test(file.type) &&
        !/\.(mkv|avi|ts|m2ts|mov|mp4|webm|wmv|flv|m4v|jpg|jpeg|png|webp|bmp)$/i.test(file.name)
      )
        continue;
      if (file.size > 20 * 1024 ** 3) oversized++;
      else if (picked.some((f) => sameFile(f, file)) || entries.some((e) => sameFile(e.file, file)))
        repeated++;
      else picked.push(file);
    }
    let fresh = picked;
    if (picked.length) {
      report("");
      try {
        const { duplicates } = await apiFetch<{ duplicates: boolean[] }>(API_PATHS.jasna + "/uploads/check", {
          method: "POST",
          body: jsonBody({ files: picked.map(({ name, size }) => ({ name, size })) }),
        });
        fresh = picked.filter((_, i) => !duplicates[i]);
      } catch (err) {
        report("检查重复文件失败，未添加，请重试：" + errorMessage(err));
        return;
      }
    }
    const uploaded = picked.length - fresh.length;
    const skipped = [
      uploaded && `${uploaded} 个已上传过的文件`,
      repeated && `${repeated} 个重复选择的文件`,
      oversized && `${oversized} 个超过 20 GB 的文件`,
    ].filter(Boolean);
    report(
      skipped.length
        ? `已跳过 ${skipped.join("、")}，新增 ${fresh.length} 个`
        : !fresh.length
          ? "没有可添加的新视频或图片"
          : "",
    );
    // 检查期间可能又添加了文件，写入时再按最新列表核对一次。
    if (fresh.length)
      setEntries((previous) => [
        ...previous,
        ...fresh.filter((file) => !previous.some((e) => sameFile(e.file, file))).map((file) => ({ file })),
      ]);
  }
  return (
    <aside
      className="js-queue"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        void add(e.dataTransfer.files);
      }}
    >
      <input
        hidden
        ref={picker}
        type="file"
        multiple
        accept="video/*,image/*,.mkv,.m2ts"
        onChange={(e) => {
          if (e.target.files) void add(e.target.files);
          e.target.value = "";
        }}
      />
      <div className="js-list">
        <section className="js-dispatch">
          <div className="js-line js-section-title">
            <strong>
              处理队列 <b>{count}</b>
            </strong>
            <button onClick={() => history()}>历史</button>
          </div>
          {!running && !queue.length && <p>队列为空，上传新文件或勾选已有文件加入队列</p>}
          {running && (
            <div className="js-item" data-stage="running">
              <strong title={running.input}>{basename(running.input)}</strong>
              <div className="js-line js-file-meta">
                <span className="js-stage">{progress?.label || "修复中"}</span>
                <button onClick={() => history(running.id)}>日志</button>
                <button title="停止处理" onClick={() => stop(running.id)}>
                  停止当前
                </button>
              </div>
              <div className="js-line js-meter js-repair">
                <progress aria-label="修复进度" max={100} value={progress?.percent} />
                <output>{progress ? progress.percent + "%" : "…"}</output>
              </div>
            </div>
          )}
          {queue.map((item) => (
            <div className="js-line js-wait" key={item.id}>
              <div>
                <strong title={item.input}>{basename(item.input)}</strong>
                <small>
                  {item.error || (item.submitted ? "正在启动" : "等待处理")} · {item.profile}
                </small>
              </div>
              <button disabled={item.submitted !== null} onClick={() => removeQueued(item.id)}>
                移出
              </button>
            </div>
          ))}
        </section>
        <JasnaLibrary
          library={library}
          tasks={tasks}
          selected={selected}
          setSelection={setSelection}
          history={history}
          report={report}
          uploadCount={entries.length}
        >
          <button className="js-drop" onClick={() => picker.current?.click()}>
            点击选择或拖放文件上传 · 单文件最大 20 GB
            <br />
            上传自动入队 · 视频修复成功后删除原片
            <br />
            服务器磁盘剩余 {diskFree == null ? "暂不可用" : formatBytes(diskFree)}
          </button>
          {entries.map((entry, i) => {
            const loaded = entry.loaded ?? 0;
            const percent = Math.min(99, Math.floor((100 * loaded) / Math.max(1, entry.file.size)));
            const retry = entry.status === "stopped" || entry.status === "failed";
            const stage = entry.submitting
              ? "正在入队"
              : entry.status === "uploading"
                ? loaded >= entry.file.size
                  ? "确认完整性"
                  : "上传中"
                : retry
                  ? entry.status === "failed"
                    ? "上传失败"
                    : "已暂停"
                  : "等待上传";
            return (
              <div className="js-item" key={i} data-stage={entry.status}>
                <div className="js-line js-file-head">
                  <Icon name={entry.file.type.startsWith("image/") ? "file" : "video"} />
                  <strong className="js-upload-name">{entry.file.name}</strong>
                  <button
                    disabled={entry.submitting}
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
                  <button
                    disabled={entry.submitting}
                    title="移除"
                    onClick={() => setEntries((list) => list.filter((e) => e.file !== entry.file))}
                  >
                    ×
                  </button>
                </div>
                <div className="js-line js-file-meta">
                  <span className="js-stage">{stage}</span>
                  <small>
                    {(loaded ? formatBytes(loaded) : "0 B") + " / "}
                    {formatBytes(entry.file.size)}
                  </small>
                </div>
                <div className="js-line js-meter">
                  <span>上传</span>
                  <progress
                    aria-label={entry.file.name + " 上传进度"}
                    max={entry.file.size || 1}
                    value={loaded}
                  />
                  <output>{percent}%</output>
                </div>
                <UploadStats entry={entry} />
              </div>
            );
          })}
        </JasnaLibrary>
      </div>
      <div className="js-line">
        <button className="js-link" onClick={() => setServer(!server)}>
          服务器路径 {server ? "−" : "＋"}
        </button>
        <small>~/jasna/file/</small>
      </div>
      {(server || config.input) && (
        <input
          aria-label="服务器路径"
          disabled={!!selected.length}
          placeholder="服务器文件或文件夹"
          value={config.input}
          onChange={(e) => change("input", e.target.value)}
        />
      )}
      <details className="js-output-settings">
        <summary>输出设置 · {config.output ? "自定义位置" : "与输入相同"}</summary>
        <div className="js-line">
          <strong>输出位置</strong>
          <button aria-pressed={!config.output} onClick={() => change("output", "")}>
            与输入相同
          </button>
        </div>
        <JasnaPath
          label="输出位置"
          placeholder={selected.length ? "~/jasna/file/ 下的原文件目录" : "服务器输出文件或目录"}
          value={config.output}
          onChange={(v) => change("output", v)}
        />
        <strong>默认输出文件名模板</strong>
        <input
          aria-label="默认输出文件名模板"
          value={config.output_pattern}
          onChange={(e) => change("output_pattern", e.target.value)}
        />
      </details>
    </aside>
  );
}
