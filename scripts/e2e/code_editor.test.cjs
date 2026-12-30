// 在线代码编辑器端到端测试：真实键盘输入，核对 torch / CUDA 提示、缩进、行号、自动保存与权限。
//
// 只连接 launch_test_hub.py 启动的测试 Hub，不要指向 8081 线上服务。用法：
//   conda activate llama-manager && python scripts/e2e/launch_test_hub.py <临时目录> 18094 &
//   PW_CORE=<playwright-core 目录> CHROME=/usr/bin/google-chrome [SHOT_DIR=<截图目录>] node scripts/e2e/code_editor.test.cjs
const { chromium } = require(process.env.PW_CORE);
const assert = require("assert/strict");
const ORIGIN = `http://127.0.0.1:${process.env.HUB_PORT || "18094"}`;
let failed = 0;

// PART=python / cuda 只跑其中一组，可并行执行；不设置则全部执行
let group = "python";
async function check(name, fn) {
  if (process.env.PART && process.env.PART !== group) return;
  try { await fn(); console.log("PASS", name); }
  catch (error) { failed++; console.log("FAIL", name, "\n   ", error.message); }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME || undefined });
  const login = async username => {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", error => { failed++; console.log("[pageerror]", error.message); });
    await page.goto(`${ORIGIN}/login`);
    assert.equal(await page.evaluate(async name => (await fetch("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username: name, password: "e2e-test-pass-123" }),
    })).status, username), 200);
    return page;
  };
  const page = await login("lihan");
  await page.goto(`${ORIGIN}/code/`);
  const content = page.locator(".cm-content");
  await content.waitFor();

  const clear = async () => { await content.focus(); await page.keyboard.press("Escape"); await page.keyboard.press("Control+a"); await page.keyboard.press("Delete"); };
  // insertText 一次放入前文，最后几个字符用按键触发提示
  const labels = async (before, typed) => {
    await clear();
    if (before) await page.keyboard.insertText(before);
    await page.keyboard.press("Escape");
    await page.keyboard.type(typed, { delay: 30 });
    await page.locator(".cm-tooltip-autocomplete li").first().waitFor({ timeout: 5000 });
    await page.waitForTimeout(150);
    return page.locator(".cm-tooltip-autocomplete .cm-completionLabel").allTextContents();
  };
  const has = async (before, typed, ...names) => {
    const found = await labels(before, typed);
    for (const name of names) assert.ok(found.includes(name), `${JSON.stringify(typed)} 缺少 ${name}：${found.slice(0, 12)}`);
    return found;
  };
  const none = async (before, typed) => {
    await clear();
    await page.keyboard.insertText(before);
    await page.keyboard.press("Escape");
    await page.keyboard.type(typed, { delay: 30 });
    await page.waitForTimeout(500);
    assert.equal(await page.locator(".cm-tooltip-autocomplete").count(), 0);
  };
  const text = () => page.evaluate(() => [...document.querySelectorAll(".cm-line")].map(line => line.textContent).join("\n"));
  const HEAD = "import torch\nimport torch.nn as nn\n";

  await check("torch. 提示", () => has(HEAD, "torch.ran", "randn", "rand"));
  await check("nn. 提示", () => has(HEAD, "nn.Lin", "Linear"));
  await check("F. 提示", () => has("import torch.nn.functional as F\n", "F.re", "relu"));
  await check("多级模块", () => has(HEAD, "torch.cuda.is_", "is_available"));
  await check("张量变量 x.", () => has(HEAD + "x = torch.randn(2, 3)\n", "x.", "shape", "view", "backward"));
  await check("常用成员排在最前", async () => assert.equal((await labels(HEAD + "x = torch.randn(2, 3)\n", "x."))[0], "shape"));
  await check("链式调用", () => has(HEAD + "x = torch.randn(2, 3)\n", "x.view(3, 2).per", "permute"));
  await check("模型变量", () => has(HEAD + "model = nn.Linear(2, 3)\n", "model.par", "parameters"));
  await check("优化器变量", () => has("from torch.optim import AdamW\nopt = AdamW(p)\n", "opt.", "step", "zero_grad"));
  await check("自定义模型 self.", () => has(HEAD + "class Net(nn.Module):\n    def __init__(self):\n        self.fc1 = nn.Linear(2, 3)\n        ", "self.", "fc1", "register_buffer"));
  await check("自定义模型实例", () => has(HEAD + "class Net(nn.Module):\n    def hello(self):\n        pass\n\nnet = Net()\n", "net.", "hello", "train"));
  await check("from import", () => has("", "from torch.utils.data import Data", "DataLoader", "Dataset"));
  await check("import 子模块", () => has("", "import torch.n", "nn"));
  await check("Python 关键字", () => has("", "ret", "return"));
  await check("注释、字符串、其他库不提示", async () => { await none(HEAD, "# torch.ran"); await none(HEAD, "'torch.ran"); await none("import numpy as np\n", "np.ar"); });
  await check("冒号后自动缩进与 Tab 缩进", async () => {
    await clear();
    await page.keyboard.type("def f(a):");
    await page.keyboard.press("Escape");
    await page.keyboard.press("Enter");
    await page.keyboard.type("1");
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await page.keyboard.type("2");
    assert.equal(await text(), "def f(a):\n    1\n        2");
    assert.ok((await page.locator(".cm-lineNumbers").innerText()).includes("3"));
  });
  await check("Tab 接受提示", async () => {
    await labels(HEAD, "torch.is_ten");
    await page.keyboard.press("Tab");
    assert.ok((await text()).endsWith("torch.is_tensor"));
  });
  if (process.env.SHOT_DIR && (process.env.PART || group) === group) { await labels(HEAD + "\nclass Net(nn.Module):\n    def __init__(self):\n        super().__init__()\n        self.fc = nn.Linear(128, 10)\n\nx = torch.randn(2, 3)  # 张量\n", "x."); await page.waitForTimeout(400); await page.screenshot({ path: `${process.env.SHOT_DIR}/python.png` }); }

  group = "cuda";
  await clear();
  await page.keyboard.insertText("py_draft = 1");
  await page.getByRole("tab", { name: "CUDA" }).click();
  const KERNEL = "__global__ void add(const float4 *pos, float *out, int n) {\n    ";
  await check("CUDA 限定符", () => has("", "__glo", "__global__"));
  await check("threadIdx.x", async () => assert.deepEqual(await has(KERNEL, "threadIdx.", "x"), ["x", "y", "z"]));
  await check("指针元素 pos[i].", async () => assert.deepEqual(await has(KERNEL, "pos[n + 1].", "x"), ["x", "y", "z", "w"]));
  await check("局部变量 float3", async () => assert.deepEqual(await has(KERNEL + "float3 a = make_float3(0, 0, 0), b;\n    ", "b.", "x"), ["x", "y", "z"]));
  await check("dim3 变量", () => has("int main() {\n    dim3 grid(4, 4);\n    ", "grid.", "x", "z"));
  await check("cudaDeviceProp 字段", () => has("int main() {\n    cudaDeviceProp prop;\n    ", "prop.", "name", "totalGlobalMem"));
  await check("自定义结构体 ->", () => has("struct Ball { float3 pos; int id, kind; };\nvoid f(Ball *ball) {\n    ", "ball->", "pos", "id", "kind"));
  await check("嵌套字段", async () => assert.deepEqual(await has("struct Ball { float3 pos; };\nvoid f(Ball *ball) {\n    ", "ball->pos.", "x"), ["x", "y", "z"]));
  await check("运行时 API", () => has(KERNEL, "cudaMal", "cudaMalloc", "cudaMallocHost"));
  await check("说明框显示在列表旁且未被裁掉", async () => {
    await labels(KERNEL, "cudaMemc");
    const box = await page.locator(".cm-completionInfo").boundingBox();
    const list = await page.locator(".cm-tooltip-autocomplete > ul").boundingBox();
    assert.ok(box.x >= list.x + list.width - 2, "说明框盖住了列表");
    assert.ok(await page.evaluate(({ x, y }) => !!document.elementFromPoint(x, y)?.closest(".cm-completionInfo"), { x: box.x + box.width / 2, y: box.y + box.height / 2 }), "说明框被裁掉");
  });
  await check("枚举常量", () => has(KERNEL, "cudaMemcpyHost", "cudaMemcpyHostToDevice"));
  await check("原子与同步函数", async () => { await has(KERNEL, "atomicA", "atomicAdd"); await has(KERNEL, "__sync", "__syncthreads"); });
  await check("#include 提示", () => has("", "#include <cuda", "cuda_runtime.h"));
  await check("花括号内自动缩进", async () => {
    await clear();
    await page.keyboard.type("__global__ void add(float *a) {");
    await page.keyboard.press("Escape");
    await page.keyboard.press("Enter");
    await page.keyboard.type("a[0] = 1;");
    assert.equal(await text(), "__global__ void add(float *a) {\n    a[0] = 1;\n}");
  });
  if (process.env.SHOT_DIR && (process.env.PART || group) === group) { await labels("#include <cuda_runtime.h>\n\n// 向量相加\n" + KERNEL + "int i = blockIdx.x * blockDim.x + threadIdx.x;\n    ", "cudaMem"); await page.waitForTimeout(400); await page.screenshot({ path: `${process.env.SHOT_DIR}/cuda.png` }); }
  await check("切换语言与刷新后保留代码", async () => {
    await clear();
    await page.keyboard.insertText("int cuda_draft;");
    await page.getByRole("tab", { name: "Python" }).click();
    assert.equal(await text(), "py_draft = 1");
    await page.reload();
    await content.waitFor();
    assert.equal(await text(), "py_draft = 1");
    await page.getByRole("tab", { name: "CUDA" }).click();
    assert.equal(await text(), "int cuda_draft;");
  });
  await check("普通账号不能访问", async () => {
    const guest = await login("guest");
    await guest.goto(`${ORIGIN}/code/`);
    assert.ok(!guest.url().includes("/code"));
  });
  await browser.close();
  process.exit(failed ? 1 : 0);
})().catch(error => { console.error(error); process.exit(1); });
