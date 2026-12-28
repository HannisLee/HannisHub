// 只连接 launch_test_hub.py 启动的隔离 Hub，验证手机终端 App 的安装信息、登录、输入、按键、字号与返回键。
// PW_CORE=<playwright-core 目录> HUB_PORT=18094 [SHOTS=<截图目录>] node scripts/e2e/terminal_app.test.cjs
const { chromium, devices } = require(process.env.PW_CORE);
const assert = require("node:assert/strict");
const port = Number(process.env.HUB_PORT || 18094);
assert.notEqual(port, 8081, "禁止连接线上 Hub");
const base = `http://127.0.0.1:${port}`;

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME || "/usr/bin/google-chrome" });
  const context = await browser.newContext({ ...devices["Pixel 7"], permissions: ["clipboard-read", "clipboard-write"] });
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  const shot = async name => { if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}.png` }); };
  const output = text => page.waitForFunction(value => document.querySelector(".xterm-rows")?.textContent.includes(value), text, { timeout: 15000 });
  const key = name => page.locator(".tapp-keys").getByRole("button", { name, exact: true });
  try {
    await page.goto(`${base}/apps/terminal/`);
    await page.getByLabel("用户名").waitFor();
    assert.equal(new URL(page.url()).pathname, "/apps/terminal/", "未登录时应留在 App 内");
    const manifests = await page.locator('link[rel="manifest"]').evaluateAll(links => links.map(link => link.getAttribute("href")));
    assert.deepEqual(manifests, ["/apps/terminal/app.webmanifest"]);
    assert.deepEqual(await page.locator('link[rel="apple-touch-icon"]').evaluateAll(links => links.map(link => link.getAttribute("href"))), ["/apps/terminal/apple-touch-icon.png"]);
    assert.equal(await page.locator('meta[name="apple-mobile-web-app-title"]').getAttribute("content"), "终端");
    const cdp = await context.newCDPSession(page);
    const parsed = await cdp.send("Page.getAppManifest");
    assert.deepEqual(parsed.errors, []);
    const install = await cdp.send("Page.getInstallabilityErrors");
    console.log("安装检查", JSON.stringify(install.installabilityErrors));
    await shot("login");
    await page.getByLabel("用户名").fill("lihan");
    await page.getByLabel("密码").fill("e2e-test-pass-123");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await page.getByRole("button", { name: "新建终端" }).waitFor();
    await shot("home");
    console.log("PASS 独立清单、图标与内置登录");

    await page.getByRole("button", { name: "新建终端" }).tap();
    await page.locator(".tapp-title svg").waitFor();
    await page.locator(".xterm-screen").tap();
    await page.keyboard.type("echo SIZE_$(stty size | tr ' ' x)_END");
    await key("回车").tap();
    await page.waitForFunction(() => /SIZE_\d+x\d+_END/.test(document.querySelector(".xterm-rows").textContent));
    const before = (await page.locator(".xterm-rows").textContent()).match(/SIZE_\d+x(\d+)_END/)[1];
    assert.ok(Number(before) >= 30 && Number(before) <= 60, `列数 ${before}`);

    await page.keyboard.type("sleep 100");
    await key("回车").tap();
    await page.waitForTimeout(300);
    await key("Ctrl").tap();
    assert.equal(await key("Ctrl").getAttribute("aria-pressed"), "true");
    await page.keyboard.type("c");
    assert.equal(await key("Ctrl").getAttribute("aria-pressed"), "false");
    await output("^C");
    await key("打开输入框").tap();
    await page.getByLabel("要发送到终端的文字").fill("echo 中文_$((40+2))");
    await shot("compose");
    await page.getByRole("button", { name: "发送并回车" }).tap();
    await output("中文_42");
    await page.evaluate(() => navigator.clipboard.writeText("echo PASTE_$((50+5))"));
    await key("粘贴").tap();
    await key("回车").tap();
    await output("PASTE_55");
    await key("上").tap();
    await key("上").tap();
    await key("回车").tap();
    await page.waitForFunction(() => document.querySelector(".xterm-rows").textContent.split("中文_42").length >= 3);
    await shot("terminal");
    console.log(`PASS 输入、Ctrl、粘贴、方向键；16px 时 ${before} 列`);

    await page.getByRole("button", { name: "更多操作" }).tap();
    for (let i = 0; i < 4; i++) await page.getByRole("button", { name: "增大字号" }).tap();
    await page.getByText("字号 20").waitFor();
    await page.waitForFunction(() => document.querySelector(".xterm-screen").getBoundingClientRect().right <= window.innerWidth);
    await shot("menu");
    await page.getByRole("button", { name: "选择和复制文字" }).tap();
    assert.match(await page.locator(".tapp-text").textContent(), /PASTE_55/);
    await page.goBack();
    await page.locator(".tapp-sheet").waitFor({ state: "detached" });
    assert.equal(await page.locator(".tapp-bar").count(), 1, "第一次返回只关闭面板");
    await page.goBack();
    await page.getByRole("heading", { name: "接入已有终端" }).waitFor();
    assert.equal(new URL(page.url()).pathname, "/apps/terminal/");
    await page.reload();
    await page.locator(".tapp-list button").first().tap();
    await output("PASTE_55");
    await page.getByRole("button", { name: "更多操作" }).tap();
    await page.getByText("字号 20").waitFor();
    console.log("PASS 字号记忆、复制文字、返回键与重新接入");

    page.on("dialog", dialog => dialog.accept());
    await page.getByRole("button", { name: "关闭终端" }).tap();
    await page.getByText("现在没有打开的终端。").waitFor();

    await page.setViewportSize({ width: 860, height: 390 });
    await page.getByRole("button", { name: "新建终端" }).tap();
    await page.locator(".tapp-title svg").waitFor();
    await shot("landscape");
    await page.setViewportSize({ width: 412, height: 839 });
    await page.getByRole("button", { name: "更多操作" }).tap();
    await page.getByRole("button", { name: "关闭终端" }).tap();
    await page.getByText("现在没有打开的终端。").waitFor();

    await page.goto(`${base}/apps/`);
    await page.getByRole("link", { name: "打开" }).waitFor();
    assert.deepEqual(await page.locator('link[rel="manifest"]').evaluateAll(links => links.map(link => link.getAttribute("href"))), ["/manifest.webmanifest"]);
    await shot("center-mobile");
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.locator('.sidebar a[href="/apps/"], .sidebar a[href="/apps"]').waitFor();
    await shot("center-desktop");
    await page.goto(`${base}/terminal`);
    await page.locator(".terminal-workspace").waitFor();
    assert.equal(await page.locator(".tapp").count(), 0);
    assert.deepEqual(errors, []);
    console.log("PASS 安装页与原终端页面");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
