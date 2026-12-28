import type { ApiErrorShape } from "./types";

export const API_PATHS = {
  hub: "/api",
  fileManager: "/api/file-manager",
  ocr: "/api/ocr",
  aiSettings: "/api/ai-settings",
  networkRecovery: "/api/network-recovery",
  httpProxy: "/api/http-proxy",
  llmRelay: "/api/llm-relay",
  chatRoom: "/api/chat-room",
  chatLobby: "/api/chat-lobby",
  users: "/api/users",
  terminal: "/api/terminal",
  terminalNotify: "/api/terminal/notify",
  llama: "/llama-manager/api",
  server: "/server/api",
  prompts: "/prompt/api",
  promptLobby: "/api/prompt-lobby",
  jasna: "/api/jasna",
  claude: "/api/claude",
  douyin: "/api/douyin/downloads",
  htmlRelay: "/api/html-relay",
} as const;

function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  const next = `${window.location.pathname}${window.location.search}`;
  window.dispatchEvent(new CustomEvent("hannishub:unauthorized", { detail: next }));
}

export class ApiError extends Error {
  status: number;
  payload: ApiErrorShape;

  constructor(status: number, payload: ApiErrorShape) {
    super(payload.detail || payload.error || payload.message || `请求失败（${status}）`);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(path, { ...init, headers, credentials: "include" });
  const payload = await response.json().catch(() => ({} as ApiErrorShape));
  if (response.status === 401) {
    redirectToLogin();
  }
  if (!response.ok) throw new ApiError(response.status, payload as ApiErrorShape);
  return payload as T;
}

export function jsonBody(value: unknown): BodyInit {
  return JSON.stringify(value);
}

export function encodePath(value: string): string {
  return encodeURIComponent(value);
}

export function uploadBinary<T>(
  path: string,
  body: XMLHttpRequestBodyInit,
  headers: Record<string, string>,
  onProgress: (percent: number, bytes: number) => void,
  timeoutMs = 0,
  method = "POST",
  signal?: AbortSignal,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open(method, path);
    request.withCredentials = true;
    request.timeout = timeoutMs;
    for (const [key, value] of Object.entries(headers)) request.setRequestHeader(key, value);
    request.upload.addEventListener("progress", event => {
      if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100), event.loaded);
    });
    request.addEventListener("load", () => {
      let payload: ApiErrorShape = {};
      try {
        payload = JSON.parse(request.responseText || "{}") as ApiErrorShape;
      } catch {
        payload = { detail: "服务未返回 JSON 响应" };
      }
      if (request.status === 401) redirectToLogin();
      if (request.status < 200 || request.status >= 300) {
        reject(new ApiError(request.status, payload));
        return;
      }
      resolve(payload as T);
    });
    request.addEventListener("error", () => reject(new Error("网络请求失败")));
    request.addEventListener("abort", () => reject(new Error("上传已取消")));
    request.addEventListener("timeout", () => reject(new Error("上传超时")));
    signal?.throwIfAborted();
    const cancel = () => request.abort();
    signal?.addEventListener("abort", cancel, { once: true });
    request.addEventListener("loadend", () => signal?.removeEventListener("abort", cancel));
    request.send(body);
  });
}

export function uploadFile(
  path: string,
  file: File,
  onProgress: (percent: number) => void,
): Promise<ApiErrorShape> {
  return uploadBinary<ApiErrorShape>(path, file, {
    "Content-Type": file.type || "application/octet-stream",
    "x-audio-filename": encodeURIComponent(file.name),
  }, onProgress);
}
