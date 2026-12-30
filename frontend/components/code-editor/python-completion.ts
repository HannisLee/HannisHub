import type { Completion, CompletionContext, CompletionResult } from "@codemirror/autocomplete";
import { chainStart, loadTorch, skipBrackets, toCompletion, type Entry, type TorchData } from "./completion-data";

/** 表达式的推断结果；none 表示明确不是 torch 对象，null 表示推断不出 */
type Value =
  | { kind: "module"; path: string }
  | { kind: "symbol"; entry: Entry }
  | { kind: "instance"; type: string }
  | { kind: "class"; name: string }
  | { kind: "object"; name: string }
  | { kind: "none" };

const DEFAULT_ALIASES: Record<string, string> = {
  torch: "torch", nn: "torch.nn", F: "torch.nn.functional", optim: "torch.optim",
};
// 常用项排在前面，越靠前优先级越高
const COMMON = new Map(("shape size view reshape to cuda cpu item detach backward grad dtype device permute transpose squeeze unsqueeze "
  + "flatten sum mean max min argmax softmax float long numpy clone contiguous expand "
  + "Module Linear Conv2d ReLU Sequential Dropout Embedding LayerNorm BatchNorm2d CrossEntropyLoss Parameter ModuleList "
  + "parameters train eval state_dict load_state_dict zero_grad step param_groups "
  + "tensor zeros ones randn rand arange cat stack matmul no_grad save load nn optim is_available Adam AdamW SGD DataLoader Dataset").split(" ").map((name, index) => [name, 59 - Math.floor(index / 2)]));

const escape = (name: string) => name.replace(/\$/g, "\\$");

class PythonScope {
  private imports = new Map<string, Value>();

  constructor(private data: TorchData, private text: string, private pos: number) {
    const add = (name: string, path: string) => this.imports.set(name, data.modules[path] ? { kind: "module", path } : { kind: "none" });
    for (const line of text.matchAll(/^[ \t]*import[ \t]+([^\n#;]+)/gm)) {
      for (const part of line[1].split(",")) {
        const match = /^\s*([\w.]+)(?:\s+as\s+(\w+))?\s*$/.exec(part);
        if (match) add(match[2] ?? match[1].split(".")[0], match[2] ? match[1] : match[1].split(".")[0]);
      }
    }
    for (const line of text.matchAll(/^[ \t]*from[ \t]+([\w.]+)[ \t]+import[ \t]+(?:\(([^)]*)\)|([^\n#;(]+))/gm)) {
      for (const part of (line[2] ?? line[3]).replace(/#[^\n]*/g, "").split(",")) {
        const match = /^\s*(\w+)(?:\s+as\s+(\w+))?\s*$/.exec(part);
        if (!match) continue;
        const entry = data.modules[line[1]]?.find(item => item[0] === match[1]);
        if (entry && entry[1] !== "module") this.imports.set(match[2] ?? match[1], { kind: "symbol", entry });
        else add(match[2] ?? match[1], `${line[1]}.${match[1]}`);
      }
    }
  }

  /** 从 start 起解析一条调用链；到 end 为止 */
  evaluate(start: number, end: number, depth = 0): Value | null {
    if (depth > 8) return null;
    const { text } = this;
    if (/["'[{\d]/.test(text[start] ?? "")) return { kind: "none" };
    const head = /^\w+/.exec(text.slice(start, Math.min(end, start + 200)));
    if (!head) return null;
    let value = this.lookup(head[0], start, depth);
    let i = start + head[0].length;
    while (i < end) {
      if (text[i] === ".") {
        const name = /^\w+/.exec(text.slice(i + 1, Math.min(end, i + 201)))?.[0];
        if (!name) break;
        value = this.member(value, name, i, depth);
        i += name.length + 1;
      } else if (text[i] === "(" || text[i] === "[") {
        const next = skipBrackets(text, i, end);
        if (next < 0) break;
        value = text[i] === "(" ? this.call(value) : this.index(value);
        i = next;
      } else break;
    }
    return value;
  }

  private call(value: Value | null): Value | null {
    if (value?.kind === "class") return { kind: "object", name: value.name };
    if (value?.kind === "symbol") return value.entry[4] ? { kind: "instance", type: value.entry[4] } : null;
    // 调用模型实例得到前向结果
    if (value?.kind === "object" || (value?.kind === "instance" && ["Module", "Sequential"].includes(value.type))) return { kind: "instance", type: "Tensor" };
    return value?.kind === "none" ? value : null;
  }

  private index(value: Value | null): Value | null {
    if (value?.kind !== "instance") return value?.kind === "none" ? value : null;
    if (value.type === "Size") return { kind: "none" };
    if (value.type === "ModuleList" || value.type === "Sequential") return { kind: "instance", type: "Module" };
    return value.type === "Tensor" ? value : null;
  }

  private member(value: Value | null, name: string, pos: number, depth: number): Value | null {
    if (!value || value.kind === "none") return value;
    if (value.kind === "module") {
      const path = `${value.path}.${name}`;
      if (this.data.modules[path]) return { kind: "module", path };
      const entry = this.data.modules[value.path].find(item => item[0] === name);
      return entry ? { kind: "symbol", entry } : null;
    }
    if (value.kind === "object") {
      const assigned = this.assignment(`self\\.${escape(name)}`, pos, depth);
      if (assigned) return assigned;
      const base = this.baseType(value.name, depth);
      return base ? this.member({ kind: "instance", type: base }, name, pos, depth) : null;
    }
    if (value.kind === "instance") {
      if (value.type === "Tensor") {
        if (name === "shape") return { kind: "instance", type: "Size" };
        if (["T", "mT", "H", "mH", "data", "grad", "real", "imag"].includes(name)) return value;
      }
      const entry = this.data.members[value.type]?.find(item => item[0] === name);
      return entry ? { kind: "symbol", entry } : null;
    }
    return null;
  }

  private lookup(name: string, pos: number, depth: number): Value | null {
    if (name === "self") {
      const owner = [...this.text.slice(0, pos).matchAll(/^[ \t]*class[ \t]+(\w+)/gm)].pop();
      return owner ? { kind: "object", name: owner[1] } : null;
    }
    const assigned = this.assignment(`(?<![\\w.])${escape(name)}`, pos, depth);
    if (assigned) return assigned;
    if (new RegExp(`^[ \\t]*class[ \\t]+${escape(name)}\\b`, "m").test(this.text)) return { kind: "class", name };
    const imported = this.imports.get(name);
    if (imported) return imported;
    return DEFAULT_ALIASES[name] ? { kind: "module", path: DEFAULT_ALIASES[name] } : null;
  }

  /** 取光标前最近一次赋值或类型标注 */
  private assignment(pattern: string, pos: number, depth: number): Value | null {
    if (depth > 8) return null;
    const before = this.text.slice(0, pos);
    const matches = [...before.matchAll(new RegExp(`${pattern}[ \\t]*(?::[ \\t]*([\\w.]+)[^=\\n,)]*)?(?:=(?!=)[ \\t]*|(?=[,)\\n]))`, "g"))];
    for (const match of matches.reverse()) {
      const after = match.index + match[0].length;
      if (match[1]) {
        const start = match.index + match[0].indexOf(match[1], match[0].indexOf(":"));
        const annotated = this.call(this.evaluate(start, start + match[1].length, depth + 1));
        if (annotated) return annotated;
      }
      // 只有行首的等号是赋值，括号内的是关键字参数
      const line = before.slice(before.lastIndexOf("\n", match.index - 1) + 1, match.index);
      if (match[0].includes("=") && !line.trim()) return this.evaluate(after, pos, depth + 1);
    }
    return null;
  }

  private baseType(name: string, depth: number): string | null {
    const match = new RegExp(`^[ \\t]*class[ \\t]+${escape(name)}[ \\t]*\\([ \\t]*([\\w.]+)`, "m").exec(this.text);
    if (!match || depth > 8) return null;
    const start = match.index + match[0].length - match[1].length;
    const base = this.evaluate(start, start + match[1].length, depth + 1);
    if (base?.kind === "class" && base.name !== name) return this.baseType(base.name, depth + 1);
    return base?.kind === "symbol" ? base.entry[4] ?? null : null;
  }

  options(value: Value | null): Completion[] {
    if (value?.kind === "none" || value?.kind === "symbol") return [];
    if (value?.kind === "module") return complete(this.data.modules[value.path]);
    if (value?.kind === "object" || value?.kind === "class") {
      const own = this.ownMembers(value.name);
      const names = new Set(own.map(item => item.label));
      const base = this.baseType(value.name, 0);
      return [...own, ...complete((base && this.data.members[base]) || []).filter(item => !names.has(item.label))];
    }
    // 推断不出类型时（例如未标注的函数参数）按张量提示
    return complete(this.data.members[value?.type ?? "Tensor"] ?? []);
  }

  /** 用户自定义类中的方法与 self 属性 */
  private ownMembers(name: string): Completion[] {
    const match = new RegExp(`^([ \\t]*)class[ \\t]+${escape(name)}\\b[^\\n]*\\n`, "m").exec(this.text);
    if (!match) return [];
    const rest = this.text.slice(match.index + match[0].length);
    const end = rest.search(new RegExp(`^[ \\t]{0,${match[1].length}}[^\\s#]`, "m"));
    const body = end < 0 ? rest : rest.slice(0, end);
    const found = new Map<string, Completion>();
    for (const item of body.matchAll(/\bself\.(\w+)[ \t]*(?::[^=\n]+)?=(?!=)/g)) found.set(item[1], { label: item[1], type: "property", boost: 60 });
    for (const item of body.matchAll(/^[ \t]*(?:async[ \t]+)?def[ \t]+(\w+)/gm)) {
      if (!item[1].startsWith("__")) found.set(item[1], { label: item[1], type: "method", boost: 60 });
    }
    return [...found.values()];
  }
}

function complete(entries: Entry[]): Completion[] {
  return entries.map(entry => toCompletion(entry, COMMON.get(entry[0]) ?? 0));
}

/** import 语句与成员访问的提示；普通标识符交给 Python 语言包自带的来源 */
export async function torchCompletion(context: CompletionContext): Promise<CompletionResult | null> {
  const line = context.state.doc.lineAt(context.pos);
  const before = line.text.slice(0, context.pos - line.from);
  const word = /\w*$/.exec(before)![0];
  const from = context.pos - word.length;
  const result = (options: Completion[]) => options.length ? { from, options, validFor: /^\w*$/ } : null;

  const imported = /^\s*from\s+([\w.]+)\s+import\s+\(?[\w\s,]*$/.exec(before);
  if (imported) return result(complete((await loadTorch()).modules[imported[1]] ?? []));
  const path = /^\s*(?:from|import)\s+(?:[\w.]+(?:\s+as\s+\w+)?\s*,\s*)*((?:\w+\.)*)\w*$/.exec(before);
  if (path) {
    if (!path[1]) return word || context.explicit ? result([{ label: "torch", type: "namespace" }]) : null;
    const { modules } = await loadTorch();
    const names = new Set(Object.keys(modules).filter(name => name.startsWith(path[1])).map(name => name.slice(path[1].length).split(".")[0]));
    return result([...names].map(name => ({ label: name, type: "namespace" })));
  }
  if (!before.slice(0, before.length - word.length).endsWith(".")) return null;
  const data = await loadTorch();
  if (context.aborted) return null;
  const text = context.state.doc.toString();
  const start = chainStart(text, from - 1);
  // 数字后的小数点、字符串方法都不属于 torch
  if (start === from - 1 || /\d/.test(text[start])) return null;
  const scope = new PythonScope(data, text, context.pos);
  return result(scope.options(scope.evaluate(start, from - 1)));
}

// 语言包只提供带模板的 def、for、if 等语句，其余关键字在此补齐
const KEYWORDS = "and as assert async await break continue del elif except finally global in is lambda nonlocal not or pass raise return self with yield".split(" ")
  .map(label => ({ label, type: "keyword" }));

export function keywordCompletion(context: CompletionContext): CompletionResult | null {
  const word = context.matchBefore(/[\w.]+/);
  return word && /^[A-Za-z_]\w*$/.test(word.text) ? { from: word.from, options: KEYWORDS, validFor: /^\w*$/ } : null;
}
