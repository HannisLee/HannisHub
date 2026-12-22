import { JasnaPath } from "./jasna-path";
import { useEffect, useRef, useState } from "react";
import { API_PATHS, apiFetch } from "../../lib/api";
import { Icon } from "../ui/icon";
import type { JasnaConfig, JasnaTaskSummary } from "./jasna-config";

export interface Entry {
  file: File;
  input?: string;
  status?: JasnaTaskSummary["status"] | "uploading";
  task?: string;
}

const statuses = {
  uploading: "上传中",
  running: "处理中",
  completed: "已完成",
  stopped: "已停止",
  failed: "失败",
};

export async function upload(file: File, signal: AbortSignal) {
  const base = API_PATHS.fileManager;
  const { resolved_roots } = await apiFetch<{ resolved_roots: string[] }>(base + "/settings", { signal });
  if (!resolved_roots[0]) throw new Error("请先在文件管理中配置上传目录");
  const id = crypto.getRandomValues(new Uint32Array(3)).join("-");
  const path = "Jasna/" + id + "/" + file.name;
  const result = await apiFetch<{ path: string }>(base + "/upload?root=0", {
    method: "POST",
    body: file,
    signal,
    headers: { "Content-Type": "application/octet-stream", "x-file-path": encodeURIComponent(path) },
  });
  return resolved_roots[0] + "/" + result.path;
}

export function localOutput(input: string, config: JasnaConfig) {
  const name = input.slice(input.lastIndexOf("/") + 1);
  const stem = name.replace(/\.[^.]+$/, "");
  const folder = config.output.trim() || input.slice(0, input.lastIndexOf("/"));
  const pattern = config.output_pattern.trim() || "{original}_out";
  if (/[\\/]/.test(pattern)) throw new Error("文件名模板不能包含路径分隔符");
  const output =
    folder.replace(/\/$/, "") +
    "/" +
    pattern.replaceAll("{original}", () => stem) +
    (/\.[a-z0-9]{2,5}$/i.test(pattern) ? "" : name.slice(stem.length));
  if (output === input) throw new Error("输出文件与输入文件重名，请修改模板");
  return output;
}

export function JasnaQueue({
  entries,
  setEntries,
  config,
  change,
  busy,
  history,
  report,
}: {
  entries: Entry[];
  setEntries: (entries: Entry[]) => void;
  config: JasnaConfig;
  change: (key: "input" | "output" | "output_pattern", value: string) => void;
  busy: boolean;
  history: (id?: string) => void;
  report: (s: string) => void;
}) {
  const picker = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);
  const [server, setServer] = useState(false);
  useEffect(() => {
    folder.current?.setAttribute("webkitdirectory", "");
  }, []);
  function add(files: FileList) {
    if (busy) return;
    const next = [...entries];
    for (const file of files) {
      if (
        !/^(video|image)\//.test(file.type) &&
        !/\.(mkv|avi|ts|m2ts|mov|mp4|webm|wmv|flv|m4v|jpg|jpeg|png|webp|bmp)$/i.test(file.name)
      )
        continue;
      if (
        !next.some(
          (e) =>
            e.file.name === file.name &&
            e.file.size === file.size &&
            e.file.lastModified === file.lastModified &&
            e.file.webkitRelativePath === file.webkitRelativePath,
        )
      )
        next.push({ file });
    }
    report(next.length === entries.length ? "没有可添加的新视频或图片" : "");
    setEntries(next);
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
        <button disabled={busy} className="js-primary" onClick={() => picker.current?.click()}>
          <Icon name="folder" />
          添加文件
        </button>
        <button disabled={busy} title="添加本地文件夹" onClick={() => folder.current?.click()}>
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
          <button className="js-drop" disabled={busy} onClick={() => picker.current?.click()}>
            拖放文件到这里
            <br />
            或使用上方按钮
          </button>
        )}
        {entries.map((entry, i) => (
          <div className="js-line" key={i}>
            <button
              className="js-name"
              title={entry.input || entry.file.name}
              onClick={() => entry.task && history(entry.task)}
            >
              {entry.file.name}
            </button>
            <small>{entry.status ? statuses[entry.status] : "等待"}</small>
            <button disabled={busy} title="移除" onClick={() => setEntries(entries.filter((e) => e !== entry))}>
              ×
            </button>
          </div>
        ))}
      </div>
      <small>队列中有 {entries.length} 个项目</small>
      {entries.length > 0 && (
        <small>开始后上传至文件管理首个目录下的 Jasna 文件夹。清空列表会保留服务器文件。</small>
      )}
      <div className="js-line js-actions">
        <button onClick={() => history()}>历史</button>
        <button disabled={busy} onClick={() => setEntries(entries.filter((e) => e.status !== "completed"))}>
          ✓ 清除已完成
        </button>
        <button disabled={busy} onClick={() => setEntries([])}>
          清空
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
        placeholder={entries.length ? "服务器输出目录" : "服务器输出文件或目录"}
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
