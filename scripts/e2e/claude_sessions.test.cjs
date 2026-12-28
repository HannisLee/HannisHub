// Claude 对话页面：目录树、分叉缩进、状态、翻页、归档、新建与续聊。使用假的 ssh 与 claude，不连接真实服务器。
// PW_CORE=<playwright-core 目录> [PYTHON=python] [CHROMIUM_PATH=<浏览器>] [SHOT_DIR=<截图目录>] node scripts/e2e/claude_sessions.test.cjs
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { once } = require("node:events");
const { setTimeout: delay } = require("node:timers/promises");
const { chromium } = require(process.env.PW_CORE);

async function main() {
  const python = process.env.PYTHON || "python";
  const root = path.resolve(__dirname, "../..");
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "hub-claude-"));
  const servers = path.join(work, "servers");
  fs.mkdirSync(servers);
  // 执行中的样例会话以本测试进程作为存活进程
  const ids = JSON.parse(execFileSync(python, ["-m", "tests.claude_fake", servers], { cwd: root }));
  const project = path.join(work, "gamma");
  fs.mkdirSync(project);
  const probe = net.createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const port = probe.address().port;
  await new Promise(resolve => probe.close(resolve));
  const env = { ...process.env, PATH: `${servers}/bin:${process.env.PATH}`, HANNISHUB_TEST_CLAUDE: "1", HANNISHUB_TEST_EXTERNAL_TERMINAL: "1", FAKE_CLAUDE_SECONDS: "6" };
  const hub = spawn(python, ["scripts/e2e/launch_test_hub.py", path.join(work, "hub"), String(port)], { cwd: root, env, stdio: "inherit" });
  let browser;
  try {
    const origin = `http://127.0.0.1:${port}`;
    for (let i = 0; ; i += 1) {
      if (await fetch(`${origin}/login`).then(r => r.ok, () => false)) break;
      assert(i < 100, "测试 Hub 未启动");
      await delay(200);
    }
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined });
    const login = async (username, options = {}) => {
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, ...options });
      const response = await context.request.post(`${origin}/api/auth/login`, { data: { username, password: "e2e-test-pass-123" }, headers: { Origin: origin } });
      assert(response.ok(), await response.text());
      return context;
    };
    const guest = await login("guest");
    for (const url of ["sessions", `sessions/${ids.root}/events`]) assert.equal((await guest.request.get(`${origin}/api/claude/${url}`)).status(), 403);

    const context = await login("lihan");
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(String(error)));
    page.on("console", item => { if (item.type() === "error" && !/404/.test(item.text())) errors.push(item.text()); });
    const shot = name => process.env.SHOT_DIR ? page.screenshot({ path: path.join(process.env.SHOT_DIR, `${name}.png`) }) : null;
    await page.goto(`${origin}/claude`);
    const list = page.getByRole("navigation", { name: "Claude 对话列表" });
    const row = title => list.locator(".cc-row", { hasText: title }).first();
    await row("训练检查").waitFor();
    assert.match(await row("正在训练").innerText(), /执行中/);
    assert.match(await row("被打断的任务").innerText(), /异常中断/);
    assert.match(await row("训练检查").innerText(), /已完成/);
    const left = async title => (await row(title).locator(".cc-row-title").boundingBox()).x;
    assert(await left("分叉实验") > await left("训练检查") + 10, "分叉应缩进显示");

    await row("训练检查").locator(".cc-row-main").click();
    await page.getByRole("heading", { name: "结论" }).waitFor();
    assert.equal(await page.locator(".cc-markdown ul ul li").innerText(), "嵌套项");
    assert.equal(await page.locator(".cc-markdown td code").innerText(), "1e-4");
    await page.getByText("执行了 1 步操作").click();
    await page.locator(".cc-step summary").click();
    await page.getByText("GPU 空闲").waitFor();
    await shot("claude-thread");

    await row("第 0 条消息").locator(".cc-row-main").click();
    await page.locator(".cc-user", { hasText: "第 449 条消息" }).waitFor();
    for (let i = 0; i < 2; i += 1) {
      await page.getByRole("button", { name: "显示更早的内容" }).click();
      await page.getByRole("button", { name: "正在读取…" }).waitFor({ state: "detached" });
      await delay(200);
    }
    assert.equal(await page.locator(".cc-user").count(), 450);

    await row("训练检查").hover();
    await row("训练检查").getByRole("button", { name: "归档" }).click();
    await row("训练检查").waitFor({ state: "detached" });
    assert.equal(await row("分叉实验").count(), 0);
    await list.getByRole("button", { name: "已归档" }).click();
    await row("分叉实验").waitFor();
    await row("训练检查").hover();
    await row("训练检查").getByRole("button", { name: "恢复" }).click();
    await list.getByRole("button", { name: "对话", exact: true }).click();
    await row("训练检查").waitFor();

    await list.getByRole("button", { name: "新建对话", exact: true }).click();
    await page.getByLabel("项目目录").fill(project);
    await shot("claude-new");
    await page.getByLabel("消息内容").fill("整理目录");
    await page.keyboard.press("Enter");
    await page.locator(".cc-head .cc-status.is-running").waitFor();
    await page.getByText("Claude 正在执行").waitFor();
    await shot("claude-running");
    await page.getByText("收到：整理目录").waitFor();
    await page.locator(".cc-head .cc-status.is-done").waitFor();
    assert.equal(await page.locator(".cc-user").count(), 1, "已发送内容不应重复显示");
    await page.getByLabel("消息内容").fill("第二轮");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: "停止" }).click();
    await page.locator(".cc-head .cc-status.is-stopped").waitFor();
    await page.reload();
    await page.getByText("收到：整理目录").waitFor();

    await row("正在训练").locator(".cc-row-main").click();
    await page.getByRole("button", { name: "分叉并发送" }).waitFor();
    await page.getByText("正在执行 Bash").waitFor();

    const phone = await (await login("lihan", { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })).newPage();
    await phone.goto(`${origin}/claude?s=${ids.root}`);
    await phone.getByRole("heading", { name: "结论" }).waitFor();
    assert(await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "手机端不应横向溢出");
    if (process.env.SHOT_DIR) await phone.screenshot({ path: path.join(process.env.SHOT_DIR, "claude-phone.png") });
    await phone.getByRole("button", { name: "返回列表" }).click();
    await phone.locator(".cc-row").first().waitFor();
    if (process.env.SHOT_DIR) await phone.screenshot({ path: path.join(process.env.SHOT_DIR, "claude-phone-list.png") });
    assert.deepEqual(errors, []);
    console.log("Claude 对话端到端测试通过");
  } finally {
    await browser?.close();
    hub.kill("SIGTERM");
    if (hub.exitCode === null) await once(hub, "exit");
    fs.rmSync(work, { recursive: true, force: true });
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
