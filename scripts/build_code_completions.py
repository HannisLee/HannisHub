"""生成在线代码编辑器的提示数据：从真实的 PyTorch 与 CUDA 头文件提取名称、签名和简介。

结果已随仓库提交，只有想升级提示对应的版本时才需要重新执行：
  <装有 torch 的 python> scripts/build_code_completions.py torch
  python scripts/build_code_completions.py cuda <cudart include 目录> <nvcc include 目录>
每个条目为 [名称, 类别, 签名, 简介, 返回类型]，末尾空字段省略。
"""
import importlib
import inspect
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "frontend/components/code-editor"

TORCH_MODULES = """torch torch.nn torch.nn.functional torch.nn.init torch.nn.utils torch.nn.utils.rnn torch.nn.parallel
torch.nn.attention torch.optim torch.optim.lr_scheduler torch.optim.swa_utils torch.utils torch.utils.data
torch.utils.data.distributed torch.utils.checkpoint torch.cuda torch.cuda.amp torch.amp torch.autograd
torch.autograd.functional torch.linalg torch.fft torch.special torch.distributed torch.distributions
torch.multiprocessing torch.backends torch.backends.cuda torch.backends.cudnn torch.backends.mps torch.jit torch.onnx
torch.func torch.sparse torch.profiler torch.random torch.compiler torch.export torch.fx torch.version""".split()


def clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def entry(name, kind, sig="", doc="", returns=""):
    item = [name, kind, clip(sig, 200), clip(doc, 160), returns]
    while not item[-1]:
        item.pop()
    return item


def describe(obj, name):
    """返回签名和一句话简介。内置函数的签名写在文档首行。"""
    doc = inspect.getdoc(obj) or ""
    paragraphs = [p.strip() for p in doc.split("\n\n") if p.strip()]
    sig = ""
    if paragraphs:
        first = paragraphs[0].splitlines()[0].strip()
        match = re.match(rf"(?:[\w.]+\.)?{re.escape(name)}(\(.*)", first)
        if match:
            sig = match.group(1)
            rest = "\n".join(paragraphs[0].splitlines()[1:]).strip()
            paragraphs = ([rest] if rest else []) + paragraphs[1:]
    if not sig:
        try:
            signature = inspect.signature(obj)
            params = [p.replace(annotation=inspect.Parameter.empty) for k, p in signature.parameters.items() if k != "self" and not k.startswith("_")]
            returns = signature.return_annotation
            sig = str(signature.replace(parameters=params, return_annotation=inspect.Signature.empty))
            if returns is not inspect.Signature.empty:
                sig += " -> " + (returns if isinstance(returns, str) else getattr(returns, "__name__", str(returns)))
        except (TypeError, ValueError):
            pass
        sig = re.sub(r"<([\w. ]+?)(?: object)? at 0x[0-9a-f]+>", r"\1", sig)
    summary = next((p for p in paragraphs if not p.startswith((".. ", "See :", "Args", "Note"))), "")
    if not summary and paragraphs:
        summary = paragraphs[0]
    summary = re.sub(r":\w+:`~?([^`]*)`", r"\1", summary).replace("``", "").replace("`", "")
    summary = re.split(r"(?<=\.)\s", " ".join(summary.split()))[0]
    return sig, summary


def build_torch():
    import torch

    classes = {
        "Tensor": torch.Tensor, "Module": torch.nn.Module, "Optimizer": torch.optim.Optimizer,
        "LRScheduler": torch.optim.lr_scheduler.LRScheduler, "DataLoader": torch.utils.data.DataLoader,
        "Dataset": torch.utils.data.Dataset, "GradScaler": torch.amp.GradScaler, "Generator": torch.Generator,
        "device": torch.device, "Stream": torch.cuda.Stream, "Event": torch.cuda.Event,
        "Distribution": torch.distributions.Distribution, "Size": torch.Size,
        "ModuleList": torch.nn.ModuleList, "Sequential": torch.nn.Sequential,
    }

    def family(cls):
        for base in cls.__mro__:
            for key, value in classes.items():
                if base is value:
                    return key
        return ""

    modules = {}
    for path in TORCH_MODULES:
        module = importlib.import_module(path)
        exported = set(getattr(module, "__all__", ()))
        items = []
        for name in sorted(set(dir(module)) | exported):
            if name.startswith("_") or not hasattr(module, name):
                continue
            obj = getattr(module, name)
            if inspect.ismodule(obj):
                if obj.__name__ in TORCH_MODULES and obj.__name__ == f"{path}.{name}":
                    items.append(entry(name, "module", obj.__name__))
                continue
            owner = getattr(obj, "__module__", None) or ""
            if name not in exported and not isinstance(obj, (torch.dtype, torch.layout, torch.memory_format)):
                # 仅保留 torch 自身的公开对象，滤掉模块内部引入的 typing、os 等名称
                if not (callable(obj) and owner.startswith("torch") and not owner.startswith("torch._")) and path not in {
                    "torch.linalg", "torch.backends.cuda", "torch.version"}:
                    continue
                if path == "torch.linalg" and not owner.startswith("torch"):
                    continue
            if inspect.isclass(obj):
                items.append(entry(name, "class", *describe(obj, name), family(obj)))
            elif callable(obj):
                sig, doc = describe(obj, name)
                items.append(entry(name, "function", sig, doc, "Tensor" if "-> Tensor" in sig else ""))
            else:
                items.append(entry(name, "constant", "" if name in exported and len(repr(obj)) > 60 else repr(obj)))
        modules[path] = items
    # cudnn、mps 等模块被包装成对象，开关类属性不会出现在 dir() 中
    modules["torch.backends.cudnn"] = [
        entry("benchmark", "constant", "bool", "自动为当前输入尺寸挑选最快的卷积算法"),
        entry("deterministic", "constant", "bool", "只使用确定性卷积算法"), entry("enabled", "constant", "bool", "是否启用 cuDNN"),
        entry("allow_tf32", "constant", "bool", "卷积是否允许使用 TF32"),
        entry("is_available", "function", "() -> bool"), entry("version", "function", "() -> int")]
    known = {item[0] for item in modules["torch"]}
    modules["torch"] += [entry(name, "constant", repr(getattr(torch, name))) for name in ("pi", "inf", "nan", "e", "newaxis") if name not in known]

    members = {}
    for key, cls in classes.items():
        items = []
        for name in sorted(dir(cls)):
            if name.startswith("_"):
                continue
            obj = getattr(cls, name)
            if callable(obj):
                sig, doc = describe(obj, name)
                items.append(entry(name, "method", sig, doc, "Tensor" if "-> Tensor" in sig else ""))
            else:
                items.append(entry(name, "property", "", describe(obj, name)[1] if inspect.isdatadescriptor(obj) else ""))
        members[key] = items
    # 多数张量方法的文档只写“See torch.xxx”，换成对应函数的简介
    for item in members["Tensor"]:
        target = re.fullmatch(r"See (torch(?:\.\w+)*)\.(\w+)(?:\(\))?\.?", item[3]) if len(item) > 3 else None
        source = next((e for e in modules.get(target[1], ()) if e[0] == target[2]), None) if target else None
        if source and len(source) > 3:
            item[3] = source[3]
        elif item[1] == "method" and len(item) > 3 and item[3].startswith("In-place version of "):
            item[3] = "原地版本，直接修改当前张量"
    # 实例属性在 __init__ 中赋值，dir(类) 看不到
    members["Module"].append(entry("training", "property", "bool", "当前是否为训练模式"))
    members["Optimizer"] += [entry("param_groups", "property", "list[dict]", "参数组，可修改其中的 lr"),
                             entry("state", "property", "dict", "优化器状态")]
    for name in ("dataset", "batch_size", "num_workers", "sampler", "batch_sampler", "pin_memory", "drop_last", "collate_fn"):
        members["DataLoader"].append(entry(name, "property"))
    return {"version": torch.__version__.split("+")[0], "modules": modules, "members": members}


def tidy(text):
    text = re.sub(r"\b(__host__|__device__|__cudart_builtin__|__device_builtin__|CUDARTAPI|extern|__THROW|__DEF_IF_HOST|__cdecl|__CUDA_MATH_CRTIMP|__\w+_DECL__|__RETURN_TYPE)\b", " ", text)
    text = re.sub(r"__dv\((\w+)\)", r"= \1", text.replace("__CUDA_DEPRECATED", " "))
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s*([(),])\s*", lambda m: {",": ", "}.get(m[1], m[1]), text)


def build_cuda(cudart, nvcc):
    runtime = (cudart / "cuda_runtime_api.h").read_text(errors="replace")
    functions = {}

    def add(name, sig, doc="", returns=""):
        if name not in functions:
            functions[name] = entry(name, "function", sig, doc, returns)

    briefs = {}
    for comment in re.finditer(r"/\*\*(.*?)\*/\s*(?:#if[^\n]*\n)?\s*([^;{]*)", runtime, re.S):
        brief = re.search(r"\\brief\s+(.*?)(?:\n\s*\*\s*\n|\Z)", comment[1], re.S)
        name = re.search(r"CUDARTAPI\s+(\w+)\s*\(", comment[2])
        if brief and name:
            briefs[name[1]] = re.sub(r"\n\s*\*", " ", brief[1])
    for match in re.finditer(r"^extern\s+([^;{]*?)CUDARTAPI\s+(\w+)\s*(\([^;]*\))\s*;", runtime, re.M):
        if not match[2].startswith("_"):
            add(match[2], f"{tidy(match[3])} -> {tidy(match[1])}", briefs.get(match[2], ""))
    # cuda_runtime.h 中的 C++ 模板重载
    for match in re.finditer(r"static __inline__ __host__ cudaError_t (cuda\w+)\s*(\([^{]*?\))\s*\{",
                             (cudart / "cuda_runtime.h").read_text(errors="replace")):
        add(match[1], f"{tidy(match[2])} -> cudaError_t")
    # 设备端函数：原子操作、同步、warp 级与数学函数
    sources = [cudart / f"{name}.h" for name in (
        "device_atomic_functions", "sm_20_atomic_functions", "sm_32_atomic_functions", "sm_35_atomic_functions",
        "sm_60_atomic_functions", "sm_20_intrinsics", "sm_30_intrinsics", "sm_32_intrinsics", "vector_functions")]
    sources += [nvcc / f"crt/{name}.h" for name in ("device_functions", "sm_70_rt", "sm_80_rt", "math_functions")]
    for source in sources:
        text = re.sub(r"/\*.*?\*/", " ", source.read_text(errors="replace"), flags=re.S)
        text = re.sub(r"//[^\n]*", "", text)
        for match in re.finditer(
                r"(?:__\w+_DECL__|extern)\s+((?:__\w+__\s+)*(?:const\s+)?[\w ]+?[\s*]+)(\w+)\s*(\([^(){};]*\))\s*(?:__\w+\s*(?:\([^)]*\))?\s*)?(?:;|(?<=__DEF_IF_HOST)|(?<=__DEF_IF_HOST\s))", text):
            name = match[2]
            if name in {"defined", "if"}:
                continue
            internal = name.startswith("_") and not name.startswith(("__sync", "__ballot", "__pop", "__clz", "__ffs", "__brev",
                                                                     "__shfl", "__threadfence", "__fence", "__prefetch"))
            if internal or name.startswith(("__shfl_sync", "__nv")) and "nv" in name:
                continue
            returns = tidy(match[1]).split(" ")[-1]
            add(name, f"{tidy(match[3])} -> {tidy(match[1])}", "", returns if name.startswith("make_") else "")
    vectors = (cudart / "vector_types.h").read_text(errors="replace")
    types, members = [], {}
    for match in re.finditer(r"struct __device_builtin__\s+(?:__\w+(?:\([^)]*\))?\s+)*(\w+)\s*\{(.*?)\}", vectors, re.S):
        fields = re.search(r"([\w ]+?)\s+((?:\w+\s*,\s*)*\w+)\s*;", match[2])
        if fields:
            members[match[1]] = [entry(field.strip(), "property", fields[1].strip()) for field in fields[2].split(",")]
    for match in re.finditer(r"__cuda_builtin_vector_align8\((\w+),\s*([^;)]*?)\s+(x(?:;[^)]*)?);?\)", vectors):
        members.setdefault(match[1], [entry(field, "property", match[2]) for field in re.findall(r"\b[xyzw]\b", match[3])])
    members["dim3"] = [entry(field, "property", "unsigned int") for field in "xyz"]
    driver = (cudart / "driver_types.h").read_text(errors="replace")
    constants = []
    for match in re.finditer(r"enum __device_builtin__ (\w+)\s*\{(.*?)\};?", driver, re.S):
        types.append(entry(match[1], "type", "enum"))
        # 错误码与设备属性的简介写在前置注释，其余写在行尾注释
        for item in re.finditer(r"^\s*(cuda\w+)\s*(?:=\s*([^,/\n]+))?,?[ \t]*(?:/\*\*<(.*?)\*/)?", match[2], re.M | re.S):
            constants.append(entry(item[1], "constant", match[1], item[3] or ""))
    for match in re.finditer(r"^struct (?:__device_builtin__ )?(cuda\w+)\s*\{(.*?)^\};?", driver, re.S | re.M):
        types.append(entry(match[1], "type", "struct"))
        fields = [entry(f[2], "property", " ".join(f[1].split()) + (f[3] or ""), f[4] or "") for f in re.finditer(
            r"^\s*((?:const |unsigned |enum |struct )*\w+(?: int| long| char)*[\s*]+)(\w+)(\[\d+\])?;[ \t]*(?:/\*\*<(.*?)\*/)?", match[2], re.M | re.S)]
        members[match[1]] = [f for f in fields if f[0] != "reserved"]
    for match in re.finditer(r"^#define\s+(cuda[A-Z]\w+)\s+(\S+)\s*(?:/\*\*<(.*?)\*/)?", driver, re.M):
        constants.append(entry(match[1], "constant", match[2], match[3] or ""))
    for name in ("cudaStream_t", "cudaEvent_t", "cudaError_t", "cudaArray_t", "cudaGraph_t", "cudaGraphNode_t",
                 "cudaGraphExec_t", "cudaTextureObject_t", "cudaSurfaceObject_t", "cudaMemPool_t", "cudaFunction_t", "cudaUUID_t"):
        types.append(entry(name, "type"))
    types += [entry(name, "type", "CUDA 向量类型") for name in members if not name.startswith("cuda")]
    version = int(re.search(r"#define CUDART_VERSION\s+(\d+)", runtime)[1])
    return {"version": f"{version // 1000}.{version % 1000 // 10}", "functions": list(functions.values()),
            "types": types, "constants": constants, "members": members}


if __name__ == "__main__":
    target = sys.argv[1]
    data = build_torch() if target == "torch" else build_cuda(Path(sys.argv[2]), Path(sys.argv[3]))
    path = OUT / f"{target}-data.json"
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(path, path.stat().st_size, data["version"])
