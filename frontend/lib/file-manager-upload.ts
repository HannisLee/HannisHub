import { API_PATHS, ApiError, apiFetch, jsonBody, uploadBinary } from "./api";
import type { FileManagerUploadResponse } from "./types";

/** 单片大小：远小于 Cloudflare 等反向代理约 100 MB 的请求体上限。 */
export const UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024;
/** 单个文件同时上传的分片数。 */
export const UPLOAD_CHUNK_CONCURRENCY = 4;
const CHUNK_RETRIES = 3;
const CHUNK_TIMEOUT_MS = 5 * 60 * 1000;

interface UploadInitResponse {
  upload_id: string;
  chunk_size: number;
  total_chunks: number;
  checksums?: Record<number, number>;
  concurrency?: number;
  integrity?: string;
}

interface ChunkedUploadOptions {
  rootIndex: number;
  directory: string;
  relativePath: string;
  file: File;
  overwrite: boolean;
  connectionId?: string;
  /** 业务页面可以单独限制会话创建入口，写入、合并和取消仍使用文件管理接口。 */
  initEndpoint?: string;
  signal?: AbortSignal;
  /** 已确认写入及正在传输的字节数之和 */
  onProgress: (loadedBytes: number, reusedBytes: number) => void;
}

/** 网络错误、超时、代理 5xx 与限流可以重试；参数或冲突类 4xx 直接失败。 */
function retryable(error: unknown): boolean {
  if (!(error instanceof ApiError)) return !(error instanceof Error && error.message === "上传已取消");
  return (
    (error.status === 409 && error.message === "分片校验失败") ||
    error.status === 0 ||
    error.status === 408 ||
    error.status === 429 ||
    error.status >= 500
  );
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

// 校验线程只接收 Blob 引用。先算好的分片直接发送，不等待整个文件。
function createChecksums(count: number, signal?: AbortSignal) {
  const jobs = new Map<number, { resolve: (crc: number) => void; reject: (reason: Error) => void }>();
  const workers: Worker[] = [];
  let failure: Error | undefined;
  function close(reason = new Error("上传已取消")) {
    failure = reason;
    signal?.removeEventListener("abort", cancel);
    workers.forEach((worker) => worker.terminate());
    jobs.forEach((job) => job.reject(reason));
    jobs.clear();
  }
  function cancel() {
    close();
  }
  for (let i = 0; i < Math.min(2, count); i++) {
    const worker = new Worker(new URL("./upload-checksum.worker.ts", import.meta.url));
    worker.onmessage = ({ data }) => {
      const job = jobs.get(data.index);
      jobs.delete(data.index);
      if (data.error) job?.reject(new Error(data.error));
      else job?.resolve(data.crc);
    };
    worker.onerror = () => close(new Error("分片校验线程启动失败，请刷新页面"));
    workers.push(worker);
  }
  signal?.addEventListener("abort", cancel, { once: true });
  return {
    close,
    calculate(index: number, blob: Blob) {
      return new Promise<number>((resolve, reject) => {
        if (failure) return reject(failure);
        jobs.set(index, { resolve, reject });
        workers[index % workers.length].postMessage({ index, blob });
      });
    },
  };
}

/** 分片并发上传单个文件：创建会话 → 并发写入各分片（失败自动重试）→ 服务端合并。 */
export async function uploadFileInChunks({
  rootIndex,
  directory,
  relativePath,
  file,
  overwrite,
  connectionId,
  initEndpoint,
  signal,
  onProgress,
}: ChunkedUploadOptions): Promise<FileManagerUploadResponse> {
  const isRemote = Boolean(connectionId && connectionId !== "local");
  const initUrl = isRemote
    ? `${API_PATHS.fileManager}/remote/${encodeURIComponent(connectionId!)}/uploads?${new URLSearchParams({ path: directory })}`
    : `${API_PATHS.fileManager}/uploads?${new URLSearchParams({ root: String(rootIndex), path: directory })}`;
  signal?.throwIfAborted();
  const session = await apiFetch<UploadInitResponse>(initEndpoint ?? initUrl, {
    method: "POST",
    body: jsonBody({
      file_path: relativePath,
      size: file.size,
      chunk_size: UPLOAD_CHUNK_BYTES,
      overwrite,
      modified: initEndpoint ? file.lastModified : undefined,
      integrity: initEndpoint ? "crc32" : undefined,
    }),
  });
  const base = isRemote
    ? `${API_PATHS.fileManager}/remote/${encodeURIComponent(connectionId!)}/uploads/${encodeURIComponent(session.upload_id)}`
    : `${API_PATHS.fileManager}/uploads/${encodeURIComponent(session.upload_id)}`;
  const inflight = new Map<number, number>();
  signal?.throwIfAborted();
  const checksums = session.checksums ? createChecksums(session.total_chunks, signal) : null;
  let confirmedBytes = 0;
  let reusedBytes = 0;
  const report = () =>
    onProgress(confirmedBytes + [...inflight.values()].reduce((sum, value) => sum + value, 0), reusedBytes);

  async function sendChunk(index: number) {
    const start = index * session.chunk_size;
    const blob = file.slice(start, Math.min(file.size, start + session.chunk_size));
    const saved = session.checksums?.[index];
    signal?.throwIfAborted();
    const checksum = await checksums?.calculate(index, blob);
    if (saved !== undefined && saved === checksum) {
      reusedBytes += blob.size;
      confirmedBytes += blob.size;
      report();
      return;
    }
    const headers: Record<string, string> = { "Content-Type": "application/octet-stream" };
    if (session.integrity === "crc32" && checksum !== undefined)
      headers["X-Chunk-CRC32"] = checksum.toString(16).padStart(8, "0");
    for (let attempt = 1; ; attempt += 1) {
      signal?.throwIfAborted();
      try {
        await uploadBinary(
          `${base}/chunks/${index}`,
          blob,
          headers,
          (_, bytes) => {
            inflight.set(index, bytes);
            report();
          },
          CHUNK_TIMEOUT_MS,
          "PUT",
          signal,
        );
        inflight.delete(index);
        confirmedBytes += blob.size;
        report();
        return;
      } catch (error) {
        inflight.delete(index);
        report();
        signal?.throwIfAborted();
        if (attempt >= CHUNK_RETRIES || !retryable(error)) {
          const reason = error instanceof Error ? error.message : String(error);
          throw new Error(`第 ${index + 1}/${session.total_chunks} 片上传失败（已尝试 ${attempt} 次）：${reason}`);
        }
        await wait(1000 * attempt);
      }
    }
  }

  try {
    let next = 0;
    let failed = false;
    const worker = async () => {
      while (!failed && next < session.total_chunks) {
        const index = next++;
        try {
          await sendChunk(index);
        } catch (error) {
          failed = true;
          throw error;
        }
      }
    };
    const results = await Promise.allSettled(
      Array.from(
        { length: Math.min(session.concurrency ?? UPLOAD_CHUNK_CONCURRENCY, 16, session.total_chunks) },
        worker,
      ),
    );
    const rejected = results.find((result): result is PromiseRejectedResult => result.status === "rejected");
    if (rejected) throw rejected.reason;
    signal?.throwIfAborted();
    return await apiFetch<FileManagerUploadResponse>(`${base}/complete`, { method: "POST" });
  } catch (error) {
    // Jasna 暂停、掉线或页面刷新后保留分片，普通上传仍在失败时清理。
    if (session.checksums) throw error;
    const reason = error instanceof Error ? error.message : String(error);
    // 尽力通知服务端清理临时文件并记录失败原因，清理失败不覆盖原始错误。
    void apiFetch(`${base}?${new URLSearchParams({ reason: reason.slice(0, 200) })}`, { method: "DELETE" }).catch(
      () => undefined,
    );
    throw error;
  } finally {
    checksums?.close();
  }
}
