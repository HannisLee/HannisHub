import type { Completion } from "@codemirror/autocomplete";

/** 提示条目：[名称, 类别, 签名, 简介, 返回类型]，由 scripts/build_code_completions.py 生成 */
export type Entry = [name: string, kind: string, signature?: string, doc?: string, returns?: string];

export interface TorchData {
  modules: Record<string, Entry[]>;
  members: Record<string, Entry[]>;
}

export interface CudaData {
  functions: Entry[];
  types: Entry[];
  constants: Entry[];
  members: Record<string, Entry[]>;
}

/** 首次需要提示时才加载，之后复用；加载失败时下次输入会重试 */
function lazy<T>(load: () => Promise<{ default: unknown }>): () => Promise<T> {
  let pending: Promise<T> | null = null;
  return () => pending ??= load().then(module => module.default as T).catch(error => {
    pending = null;
    throw error;
  });
}

export const loadTorch = lazy<TorchData>(() => import("./torch-data.json"));
export const loadCuda = lazy<CudaData>(() => import("./cuda-data.json"));

export function toCompletion([name, kind, signature = "", doc = ""]: Entry, boost = 0): Completion {
  const icons: Record<string, string> = { module: "namespace" };
  return {
    label: name,
    type: icons[kind] ?? kind,
    detail: signature.length > 30 ? `${signature.slice(0, 29)}…` : signature,
    boost,
    info: signature.length > 30 || doc ? () => {
      const box = document.createElement("div");
      if (signature) box.appendChild(document.createElement("code")).textContent = `${name}${signature.startsWith("(") ? "" : ": "}${signature}`;
      if (doc) box.appendChild(document.createElement("p")).textContent = doc;
      return box;
    } : undefined,
  };
}

const OPENING: Record<string, string> = { ")": "(", "]": "[", "}": "{" };
const CLOSING: Record<string, string> = { "(": ")", "[": "]", "{": "}" };

/** 从开括号起找到配对括号之后的位置，未闭合时返回 -1 */
export function skipBrackets(text: string, start: number, end: number): number {
  const stack: string[] = [];
  let quote = "";
  for (let i = start; i < end; i++) {
    const char = text[i];
    if (quote) {
      if (char === "\\") i++;
      else if (char === quote) quote = "";
    } else if (char === '"' || char === "'") quote = char;
    else if (CLOSING[char]) stack.push(CLOSING[char]);
    else if (OPENING[char] && stack.pop() === char && !stack.length) return i + 1;
  }
  return -1;
}

/** 从成员访问符向前找到整个调用链的起点，例如 a.b(c)[0] */
export function chainStart(text: string, end: number): number {
  let i = end;
  while (i > 0) {
    const char = text[i - 1];
    if (/\w/.test(char)) i--;
    else if (char === "." || (char === ">" && text[i - 2] === "-")) i -= char === "." ? 1 : 2;
    else if (OPENING[char]) {
      const stack = [OPENING[char]];
      i--;
      while (i > 0 && stack.length) {
        const inner = text[--i];
        if (OPENING[inner]) stack.push(OPENING[inner]);
        else if (inner === stack[stack.length - 1]) stack.pop();
      }
      if (stack.length) return end;
    } else break;
  }
  return i;
}
