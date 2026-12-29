// 只连接 launch_test_hub.py 启动的隔离 Hub，验证手机终端 App 的安装信息、登录、输入、按键、字号与返回键。
// PW_CORE=<playwright-core 目录> HUB_PORT=18094 [SHOTS=<截图目录>] node scripts/e2e/terminal_app.test.cjs
const { chromium, devices } = require(process.env.PW_CORE);
const assert = require("node:assert/strict");
const port = Number(process.env.HUB_PORT || 18094);
assert.notEqual(port, 8081, "禁止连接线上 Hub");
const base = `http://127.0.0.1:${port}`;

(async () => {
  // 改写过的页面会被视为外部来源，关闭本地网络检查后才能连接测试 Hub 的 WebSocket
  const browser = await chromium.launch({ executablePath: process.env.CHROME || "/usr/bin/google-chrome", args: ["--disable-features=LocalNetworkAccessChecks,LocalNetworkAccessChecksWebSockets"] });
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
    assert.equal(await page.locator('meta[name="apple-mobile-web-app-title"]').getAttribute("content"), "掌上终端");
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
    await page.getByText("现在没有打开的终端。").waitFor();
    const primary = await page.getByRole("button", { name: "新建终端" }).boundingBox();
    assert.ok(primary.height >= 44 && primary.height <= 56, `首页主按钮高度 ${primary.height}`);
    await shot("home");
    console.log("PASS 独立清单、图标与内置登录");

    await page.getByRole("button", { name: "新建终端" }).tap();
    await page.locator(".tapp-title svg").waitFor();
    await page.locator(".xterm-screen").tap();
    assert.equal(await page.locator(".tapp-keys").count(), 0, "按键栏默认隐藏");
    await page.keyboard.type("echo SIZE_$(stty size | tr ' ' x)_END");
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => /SIZE_\d+x\d+_END/.test(document.querySelector(".xterm-rows").textContent));
    const before = (await page.locator(".xterm-rows").textContent()).match(/SIZE_\d+x(\d+)_END/)[1];
    assert.ok(Number(before) >= 28 && Number(before) <= 60, `列数 ${before}`);

    await page.keyboard.type("sleep 100");
    await page.keyboard.press("Enter");
    await page.waitForTimeout(300);
    await page.getByRole("button", { name: "更多操作" }).tap();
    await page.getByRole("button", { name: /显示按键栏/ }).tap();
    await page.locator(".xterm-screen").tap();
    await key("Ctrl").tap();
    assert.equal(await key("Ctrl").getAttribute("aria-pressed"), "true");
    await page.keyboard.type("c");
    assert.equal(await key("Ctrl").getAttribute("aria-pressed"), "false");
    await output("^C");
    const dock = page.locator(".tapp-dock");
    const input = dock.locator("textarea");
    const button = name => dock.getByRole("button", { name, exact: true });
    assert.deepEqual(await dock.getByRole("button").allTextContents(), ["删除", "转英文", "语音", "发送"], "横条只有四个按钮");
    const boxes = {};
    for (const name of ["删除", "转英文", "语音", "发送"]) boxes[name] = await button(name).boundingBox();
    assert.equal(new Set(Object.values(boxes).map(item => Math.round(item.y))).size, 1, "按钮在同一行");
    assert.ok(boxes["语音"].width > boxes["发送"].width * 1.5 && boxes["语音"].height >= 40, "语音按钮更大");
    assert.ok((await dock.boundingBox()).height <= 110, "横条不应占用过多屏幕");
    const inputBox = await input.boundingBox();
    assert.ok(inputBox.y + inputBox.height <= boxes["语音"].y, "输入框在按钮上方");
    const width = page.viewportSize().width;
    const [dockBox, screenBox] = [await dock.boundingBox(), await page.locator(".xterm-screen").boundingBox()];
    assert.ok(Math.abs(dockBox.y + dockBox.height - page.viewportSize().height) < 1 && dockBox.width === width, "横条贴底占满宽度");
    assert.ok(width - screenBox.x - screenBox.width < 15, `终端右侧空白 ${width - screenBox.x - screenBox.width}`);
    await input.fill(Array.from({ length: 5 }, (_, index) => `第 ${index + 1} 行`).join("\n"));
    assert.ok((await input.boundingBox()).height > 130, "输入框应随内容增高");
    assert.equal((await page.locator(".xterm-screen").boundingBox()).height, screenBox.height, "输入框增高不应改变终端行数");
    await shot("prompt-long");
    await button("删除").tap();
    assert.equal(await input.inputValue(), "");
    await button("恢复").tap();
    assert.match(await input.inputValue(), /第 5 行/);
    await input.fill("echo 中文_$((40+2))");
    await shot("prompt");
    // 模拟 iOS 键盘：可见高度变小，横条必须整体位于可见区域
    await page.evaluate(() => { const root = document.documentElement; root.style.setProperty("--tapp-height", "440px"); root.classList.add("tapp-keyboard"); });
    const box = await dock.boundingBox();
    assert.ok(box.y > 100 && box.y + box.height <= 440.5, `键盘弹出时横条位置 ${JSON.stringify(box)}`);
    await shot("prompt-keyboard");
    await page.evaluate(() => window.dispatchEvent(new Event("resize")));
    await button("发送").tap();
    assert.equal(await input.inputValue(), "", "发送后清空");
    await output("中文_42");
    await page.evaluate(() => navigator.clipboard.writeText("echo PASTE_$((50+5))"));
    await key("粘贴").tap();
    await page.locator(".xterm-screen").tap();
    await page.keyboard.press("Enter");
    await output("PASTE_55");
    await key("上").tap();
    await key("上").tap();
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => document.querySelector(".xterm-rows").textContent.split("中文_42").length >= 3);
    await shot("terminal");
    console.log(`PASS 输入、Ctrl、提示词横条、粘贴、方向键；默认字号时 ${before} 列`);

    await page.getByRole("button", { name: "更多操作" }).tap();
    while (!(await page.getByText("字号 20").count())) await page.getByRole("button", { name: "增大字号" }).tap();
    await page.getByText("字号 20").waitFor();
    await page.waitForFunction(() => document.querySelector(".xterm-screen").getBoundingClientRect().right <= window.innerWidth);
    await shot("menu");
    await page.getByRole("button", { name: /隐藏按键栏/ }).tap();
    await page.locator(".tapp-keys").waitFor({ state: "detached" });
    await shot("terminal-plain");
    await page.getByRole("button", { name: "更多操作" }).tap();
    await page.getByRole("button", { name: "选择和复制文字" }).tap();
    assert.match(await page.locator(".tapp-text").textContent(), /PASTE_55/);
    await page.goBack();
    await page.locator(".tapp-sheet").waitFor({ state: "detached" });
    assert.equal(await page.locator(".tapp-bar").count(), 1, "第一次返回只关闭面板");
    await page.goBack();
    await page.getByRole("heading", { name: "接入已有终端" }).waitFor();
    assert.equal(new URL(page.url()).pathname, "/apps/terminal/");
    await shot("home-list");
    // 后两组是 2608×1200 手机在不同「显示大小」下的页面尺寸
    for (const [w, h, dpr] of [[360, 780, 3], [390, 844, 3], [430, 932, 3], [400, 869, 3], [480, 1043, 2.5]]) {
      const phone = await browser.newContext({ ...devices["Pixel 7"], deviceScaleFactor: dpr, viewport: { width: w, height: h }, screen: { width: w, height: h }, storageState: await context.storageState() });
      const other = await phone.newPage();
      await other.goto(`${base}/apps/terminal/`);
      await other.locator(".tapp-home .tapp-list button").first().waitFor();
      const layout = await other.evaluate(() => ({ overflow: document.querySelector(".tapp-scroll").scrollWidth - window.innerWidth, title: parseFloat(getComputedStyle(document.querySelector(".tapp-home h1")).fontSize) }));
      assert.ok(layout.overflow <= 0, `${w} 宽时首页横向溢出`);
      assert.ok(Math.abs(layout.title - 24 * Math.min(1.4, Math.max(1, w / 390))) < 0.5, `${w} 宽时标题 ${layout.title}`);
      if (process.env.SHOTS) await other.screenshot({ path: `${process.env.SHOTS}/home-${w}.png` });
      await other.locator(".tapp-home .tapp-list button").first().tap();
      await other.locator(".tapp-title svg").waitFor();
      const fits = await other.locator(".tapp-dock button").evaluateAll(list => list.every(item => item.scrollWidth <= item.clientWidth + 1));
      assert.ok(fits, `${w} 宽时横条按钮文字溢出`);
      const pad = await other.locator(".tapp-dock").evaluate(dock => dock.getBoundingClientRect().height - dock.querySelector(".prompt-pad").getBoundingClientRect().height);
      assert.ok(Math.abs(pad) < 2, `${w} 宽时横条占位偏差 ${pad}`);
      if (process.env.SHOTS) await other.screenshot({ path: `${process.env.SHOTS}/term-${w}.png` });
      await phone.close();
    }
    // 「桌面版网站」：浏览器忽略手机宽度、按 980 排版，界面仍须与手机宽度时一致并铺满可见区域
    const wide = await browser.newContext({ ...devices["Pixel 7"], deviceScaleFactor: 3, viewport: { width: 400, height: 869 }, screen: { width: 400, height: 869 }, storageState: await context.storageState() });
    const desk = await wide.newPage();
    await desk.route(/\/apps\/terminal\//, async route => {
      const type = route.request().resourceType();
      if (type !== "document") return route.continue();
      const response = await route.fetch();
      await route.fulfill({ response, body: (await response.text()).replaceAll("width=device-width, initial-scale=1", "width=980") });
    });
    await desk.goto(`${base}/apps/terminal/`);
    await desk.locator(".tapp-home .tapp-list button").first().waitFor();
    assert.equal(await desk.evaluate(() => window.innerWidth), 980, "应处于 980 宽排版");
    // 换算为可见区域内的比例：左、右、上、下
    const covers = () => desk.evaluate(() => {
      const view = window.visualViewport;
      const rect = selector => { const item = document.querySelector(selector).getBoundingClientRect(); return [(item.left - view.offsetLeft) / view.width, (item.right - view.offsetLeft) / view.width, (item.top - view.offsetTop) / view.height, (item.bottom - view.offsetTop) / view.height]; };
      return { app: rect(".tapp"), dock: document.querySelector(".tapp-dock") && rect(".tapp-dock"), scale: view.scale };
    });
    const same = (actual, expected, label) => actual.forEach((value, index) => assert.ok(Math.abs(value - expected[index]) < 0.01, `${label} ${actual}`));
    same((await covers()).app, [0, 1, 0, 1], "桌面版网站首页");
    if (process.env.SHOTS) await desk.screenshot({ path: `${process.env.SHOTS}/desk-home.png` });
    await desk.locator(".tapp-home .tapp-list button").first().tap();
    await desk.locator(".tapp-title svg").waitFor();
    await desk.waitForTimeout(400);
    if (process.env.SHOTS) await desk.screenshot({ path: `${process.env.SHOTS}/desk-term.png` });
    const fill = await desk.evaluate(() => { const a = document.querySelector(".xterm-screen").getBoundingClientRect(); return a.right / window.innerWidth; });
    assert.ok(fill > 0.95 && fill <= 1, `终端文字应占满宽度 ${fill}`);
    const zoomed = await wide.newCDPSession(desk);
    await zoomed.send("Emulation.setPageScaleFactor", { pageScaleFactor: 1 });
    await desk.waitForTimeout(500);
    const after = await covers();
    console.log("局部放大后", JSON.stringify(after));
    same(after.app, [0, 1, 0, 1], "局部放大后");
    same(after.dock.slice(0, 2), [0, 1], "局部放大后横条");
    await wide.close();
    console.log("PASS 桌面版网站模式铺满屏幕");
    console.log("PASS 360 / 390 / 430 宽度与 2608×1200 单机适配");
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
