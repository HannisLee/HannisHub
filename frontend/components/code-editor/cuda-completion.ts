import type { Completion, CompletionContext, CompletionResult } from "@codemirror/autocomplete";
import { chainStart, loadCuda, skipBrackets, toCompletion, type CudaData, type Entry } from "./completion-data";

export const CUDA_QUALIFIERS: Entry[] = [
  ["__global__", "keyword", "", "声明在 GPU 上执行、由主机调用的 kernel，返回类型必须为 void"],
  ["__device__", "keyword", "", "在 GPU 上执行并只能由 GPU 调用的函数，或位于全局显存的变量"],
  ["__host__", "keyword", "", "在 CPU 上执行的函数，可与 __device__ 同时使用"],
  ["__shared__", "keyword", "", "线程块内共享内存变量"],
  ["__constant__", "keyword", "", "常量内存变量"],
  ["__managed__", "keyword", "", "主机与设备均可访问的托管内存变量"],
  ["__restrict__", "keyword", "", "声明指针没有别名"],
  ["__forceinline__", "keyword", "", "强制内联"],
  ["__noinline__", "keyword", "", "禁止内联"],
  ["__launch_bounds__", "keyword", "(maxThreadsPerBlock, minBlocksPerMultiprocessor)", "限制 kernel 的寄存器使用"],
];
export const CUDA_VARIABLES: Entry[] = [
  ["threadIdx", "variable", "uint3", "当前线程在线程块内的索引"],
  ["blockIdx", "variable", "uint3", "当前线程块在网格内的索引"],
  ["blockDim", "variable", "dim3", "线程块的尺寸"],
  ["gridDim", "variable", "dim3", "网格的尺寸"],
  ["warpSize", "variable", "int", "一个 warp 的线程数，通常为 32"],
];
const EXTRA_FUNCTIONS: Entry[] = [
  ["tex1D", "function", "(cudaTextureObject_t texObject, float x) -> T", "一维纹理采样，需写明模板类型，如 tex1D<float>"],
  ["tex2D", "function", "(cudaTextureObject_t texObject, float x, float y) -> T", "二维纹理采样，需写明模板类型，如 tex2D<float>"],
  ["tex3D", "function", "(cudaTextureObject_t texObject, float x, float y, float z) -> T", "三维纹理采样"],
  ["surf2Dread", "function", "(cudaSurfaceObject_t surfObject, int x, int y) -> T", "读取二维表面，x 以字节为单位"],
  ["surf2Dwrite", "function", "(T data, cudaSurfaceObject_t surfObject, int x, int y) -> void", "写入二维表面，x 以字节为单位"],
  ["printf", "function", "(const char *format, ...) -> int", "主机与设备端均可使用"],
  ["malloc", "function", "(size_t size) -> void*"],
  ["free", "function", "(void *ptr) -> void"],
  ["memcpy", "function", "(void *dst, const void *src, size_t n) -> void*"],
  ["memset", "function", "(void *ptr, int value, size_t n) -> void*"],
  ["assert", "function", "(expression) -> void"],
];
const KEYWORDS = ("auto bool break case catch char class const constexpr continue default delete do double else enum explicit extern false float for "
  + "friend if inline int long namespace new nullptr operator private protected public return short signed sizeof static static_cast "
  + "reinterpret_cast struct switch template this throw true try typedef typename union unsigned using virtual void volatile while "
  + "size_t int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t").split(" ");
const STD = "vector string array pair tuple map unordered_map set unique_ptr shared_ptr make_unique make_shared cout cerr endl move swap min max sort fill copy accumulate function chrono thread mutex ifstream ofstream to_string size_t runtime_error exception".split(" ");
const VECTOR = "size data begin end push_back emplace_back pop_back resize reserve clear empty front back at insert erase assign capacity".split(" ");
const HEADERS = ("cuda_runtime.h cuda.h cuComplex.h cuda_fp16.h cuda_bf16.h cooperative_groups.h cooperative_groups/reduce.h cooperative_groups/scan.h "
  + "math_constants.h cublas_v2.h cufft.h cusparse.h curand.h curand_kernel.h cusolverDn.h nccl.h nvtx3/nvToolsExt.h thrust/device_vector.h thrust/host_vector.h thrust/sort.h thrust/reduce.h "
  + "thrust/transform.h thrust/copy.h stdio.h stdlib.h stdint.h string.h math.h assert.h iostream vector string algorithm memory cmath cstdio cstdlib cstdint chrono fstream").split(" ");
const DIRECTIVES = "include define undef ifdef ifndef if elif else endif pragma error".split(" ");

// 常用运行时函数排在前面，其余函数排在类型和枚举常量之前
const COMMON = ("cudaMalloc cudaFree cudaMemcpy cudaMemset cudaDeviceSynchronize cudaMallocManaged cudaMallocHost cudaFreeHost cudaMemcpyAsync "
  + "cudaMemcpyHostToDevice cudaMemcpyDeviceToHost cudaMemcpyDeviceToDevice cudaSuccess cudaGetErrorString cudaGetLastError cudaError_t cudaSetDevice cudaGetDeviceCount "
  + "cudaGetDeviceProperties cudaDeviceProp cudaStream_t cudaStreamCreate cudaStreamSynchronize cudaEvent_t cudaEventCreate cudaEventRecord "
  + "__syncthreads atomicAdd dim3 float3 float4 make_float3 make_float4").split(" ");
const boostOf = (entry: Entry) => COMMON.includes(entry[0]) ? 39 - COMMON.indexOf(entry[0]) : entry[1] === "function" ? 5 : 0;

const plain = (names: string[], type: string): Completion[] => names.map(label => ({ label, type }));

/** 去掉注释，避免把注释里的文字当成声明 */
const stripComments = (text: string) => text.replace(/\/\*[\s\S]*?(?:\*\/|$)|\/\/[^\n]*/g, match => match.replace(/[^\n]/g, " "));

/** 解析当前文件里定义的结构体字段 */
function localStructs(text: string): Record<string, Entry[]> {
  const result: Record<string, Entry[]> = {};
  for (const match of text.matchAll(/\b(?:struct|class)\s+(?:__\w+__\s+)*(\w+)[^;{(]*\{/g)) {
    const open = match.index + match[0].length - 1;
    const end = skipBrackets(text, open, text.length);
    // 抹去函数体与嵌套花括号，只留下顶层声明
    let body = text.slice(open + 1, end < 0 ? text.length : end - 1);
    for (let previous = ""; previous !== body;) {
      previous = body;
      body = body.replace(/\{[^{}]*\}/g, ";");
    }
    const fields: Entry[] = [];
    for (const statement of body.split(";")) {
      const code = statement.replace(/\b(?:public|private|protected)\s*:/g, "").trim();
      const method = /^([\w:<>\s*&,]+?)[\s*&]+(\w+)\s*(\([^]*\))/.exec(code);
      if (method) {
        fields.push([method[2], "method", `${method[3].replace(/\s+/g, " ")} -> ${method[1].trim()}`]);
        continue;
      }
      const field = /^((?:const\s+|unsigned\s+|struct\s+)*[\w:]+(?:<[^;]*>)?)[\s*&]+(\w[^=({]*)/.exec(code);
      if (!field) continue;
      for (const part of field[2].split(",")) {
        const name = /\w+/.exec(part)?.[0];
        if (name) fields.push([name, "property", field[1]]);
      }
    }
    result[match[1]] = fields;
  }
  return result;
}

/** 推断成员访问左侧的类型名，例如 pos[i].、prop.、make_float4(…). */
function typeOf(data: CudaData, members: Record<string, Entry[]>, text: string, start: number, end: number): string | null {
  const parts: string[] = [];
  let called = false;
  for (let i = start; i < end;) {
    const name = /^\w+/.exec(text.slice(i, Math.min(end, i + 200)))?.[0];
    if (name) {
      parts.push(name);
      i += name.length;
    } else if (text[i] === "(" || text[i] === "[") {
      if (text[i] === "(" && parts.length === 1) called = true;
      const next = skipBrackets(text, i, end);
      if (next < 0) return null;
      i = next;
    } else i++;
  }
  const [head, ...rest] = parts;
  if (!head) return null;
  let type: string | null = CUDA_VARIABLES.find(item => item[0] === head)?.[2] ?? null;
  if (called) type = data.functions.find(item => item[0] === head)?.[4] ?? (members[head] ? head : null);
  else if (!type) {
    // 声明可以是 T a, *b = …，取光标前离得最近的一处
    const pattern = new RegExp(`\\b([A-Za-z_]\\w*)(?:\\s*<[^;(){}]*>)?(?:\\s+(?:const|__restrict__|restrict))*[\\s*&]+(?:(?:const|__restrict__|restrict)\\s+)*(?:\\w+(?:\\s*\\[[^\\]]*\\])*(?:\\s*(?:=(?:[^,;(){}]|\\([^;(){}]*\\))*|\\([^;(){}]*\\)))?\\s*,[\\s*&]*)*${head}\\b`, "g");
    for (const match of text.slice(0, start).matchAll(pattern)) {
      if (members[match[1]] || match[1] === "vector" || match[1] === "string") type = match[1];
    }
  }
  for (const name of rest) {
    const field = type ? members[type]?.find(item => item[0] === name) : null;
    type = field?.[2]?.split(/\W/)[0] ?? null;
  }
  return type;
}

let cache: { data: CudaData; options: Completion[]; names: Set<string> } | null = null;

function globals(data: CudaData) {
  if (cache?.data !== data) {
    const options = [
      ...CUDA_QUALIFIERS.map(item => toCompletion(item, 40)),
      ...CUDA_VARIABLES.map(item => toCompletion(item, 40)),
      ...plain(KEYWORDS, "keyword"),
      ...[...EXTRA_FUNCTIONS, ...data.functions, ...data.types, ...data.constants].map(item => toCompletion(item, boostOf(item))),
    ];
    cache = { data, options, names: new Set(options.map(item => item.label)) };
  }
  return cache;
}

export async function cudaCompletion(context: CompletionContext): Promise<CompletionResult | null> {
  const line = context.state.doc.lineAt(context.pos);
  const before = line.text.slice(0, context.pos - line.from);
  const header = /^\s*#\s*include\s*[<"]([\w./]*)$/.exec(before);
  if (header) return { from: context.pos - header[1].length, options: plain(HEADERS, "text"), validFor: /^[\w./]*$/ };
  const directive = /^\s*#\s*(\w*)$/.exec(before);
  if (directive) return { from: context.pos - directive[1].length, options: plain(DIRECTIVES, "keyword"), validFor: /^\w*$/ };

  const word = /\w*$/.exec(before)![0];
  const from = context.pos - word.length;
  const prefix = before.slice(0, before.length - word.length);
  const result = (options: Completion[]) => options.length ? { from, options, validFor: /^\w*$/ } : null;
  if (/\bstd::$/.test(prefix)) return result(plain(STD, "class"));
  if (prefix.endsWith("::") || /^\d/.test(word)) return null;

  const access = /(\.|->)$/.exec(prefix)?.[1];
  if (!access && !word && !context.explicit) return null;
  const data = await loadCuda();
  if (context.aborted) return null;
  const text = stripComments(context.state.doc.toString());
  if (access) {
    const end = from - access.length;
    const start = chainStart(text, end);
    if (start === end || /\d/.test(text[start])) return null;
    const members = { ...data.members, ...localStructs(text) };
    const type = typeOf(data, members, text, start, end);
    if (type === "vector" || type === "string") return result(plain(VECTOR, "method"));
    // 按声明顺序排列，x y z w 不会被字母序打乱
    return result((type && members[type] || []).map((item, index) => toCompletion(item, Math.max(0, 90 - index))));
  }
  const { options, names } = globals(data);
  const local = new Set<string>();
  for (const match of text.matchAll(/[A-Za-z_]\w*/g)) {
    if (match.index !== from && match[0].length > 1 && !names.has(match[0])) local.add(match[0]);
  }
  return result([...[...local].map(label => ({ label, type: "variable", boost: 20 })), ...options]);
}
