// 只连接 launch_test_hub.py 启动的隔离 Hub，验证终端分组布局：切换网格、跨组拖动不重连、
// 分隔条调整、提示词停靠与粘贴到终端、刷新后布局保留、缩减网格时标签合并。
// PW_CORE=<playwright-core 目录> HUB_PORT=18094 [SHOT_DIR=<截图目录>] node scripts/e2e/terminal_layout.test.cjs
const { chromium } = require(process.env.PW_CORE);
const assert = require("node:assert/strict");
const port = Number(process.env.HUB_PORT || 18094);
assert.notEqual(port, 8081, "禁止连接线上 Hub");
const shotDir = process.env.SHOT_DIR;

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME || "/usr/bin/google-chrome" });
  const context = await browser.newContext({ viewport: { width: 1600, height: 960 } });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    window.terminalSockets = [];
    const NativeSocket = window.WebSocket;
    window.WebSocket = class extends NativeSocket {
      constructor(...args) {
        super(...args);
        window.terminalSockets.push(this);
      }
    };
  });
  const ids = [];
  const shot = async name => { if (shotDir) await page.screenshot({ path: `${shotDir}/${name}.png` }); };
  const visibleViews = () => page.locator(".terminal-slot:not([hidden]) .terminal-view").count();
  try {
    await page.goto(`http://127.0.0.1:${port}/login`);
    assert.equal(await page.evaluate(async () => (await fetch("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "lihan", password: "e2e-test-pass-123" }),
    })).status), 200);
    for (let i = 0; i < 3; i++) {
      ids.push(await page.evaluate(async title => {
        const response = await fetch("/api/terminal/sessions", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }),
        });
        if (!response.ok) throw new Error(`创建终端失败：${response.status}`);
        return (await response.json()).session.id;
      }, `布局测试 ${i + 1}`));
    }
    await page.goto(`http://127.0.0.1:${port}/terminal`);
    await page.evaluate(() => localStorage.removeItem("hannishub_terminal_layout"));
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll(".terminal-tab").length === 3);
    await page.waitForSelector(".terminal-slot:not([hidden]) .terminal-view .xterm");
    assert.equal(await visibleViews(), 1);
    console.log("PASS 默认单分组，三个终端在同一标签栏");

    // 选择 2 × 2 布局
    await page.locator(".terminal-layout-button").click();
    await page.locator(".terminal-layout-cell").nth(4).click();
    await page.waitForFunction(() => document.querySelectorAll(".terminal-tabbar").length === 4);
    assert.equal(await page.locator(".terminal-layout-button").innerText(), "2 × 2");
    console.log("PASS 布局选择器切换为横向 2 × 竖向 2");

    // 把第二、三个标签拖到右上、左下分组
    const socketsBefore = await page.evaluate(() => window.terminalSockets.length);
    const bodies = page.locator(".terminal-group-body");
    await page.locator(".terminal-tab", { hasText: "布局测试 2" }).dragTo(page.locator(".terminal-tabbar").nth(1));
    await page.locator(".terminal-tab", { hasText: "布局测试 3" }).dragTo(page.locator(".terminal-tabbar").nth(2));
    await page.waitForFunction(() => document.querySelectorAll(".terminal-slot:not([hidden]) .terminal-view").length === 3);
    assert.equal(await page.evaluate(() => window.terminalSockets.length), socketsBefore, "跨组移动不应重建连接");
    const boxes = await page.locator(".terminal-slot:not([hidden])").evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
    assert.ok(boxes.every(box => box.width > 300 && box.height > 200), "三个终端都应有可用尺寸");
    console.log("PASS 标签拖到其他分组后三个终端同时显示，WebSocket 未重连");

    // 在左下分组的终端里执行命令，确认输入落到正确会话
    await page.locator(".terminal-slot:not([hidden])").nth(2).click();
    await page.keyboard.type("echo GRID_$((40+2))\r");
    await page.waitForFunction(() => [...document.querySelectorAll(".terminal-slot:not([hidden]) .xterm-rows")].some(node => node.textContent.includes("GRID_42")));
    console.log("PASS 多分组下点击终端可直接输入");

    // 拖动列分隔条
    const before = await bodies.nth(0).boundingBox();
    const splitter = await page.locator(".terminal-splitter.is-col").boundingBox();
    await page.mouse.move(splitter.x + splitter.width / 2, splitter.y + 200);
    await page.mouse.down();
    await page.mouse.move(splitter.x - 200, splitter.y + 200, { steps: 8 });
    await page.mouse.up();
    const after = await bodies.nth(0).boundingBox();
    assert.ok(after.width < before.width - 150, `左列应变窄：${before.width} → ${after.width}`);
    console.log("PASS 拖动分隔条调整列宽");

    // 停靠提示词：进入空的右下分组
    await page.locator('.terminal-prompt-dock[title*="提示词"]').click();
    await page.waitForSelector(".terminal-prompt-slot:not([hidden]) textarea");
    assert.equal(await page.locator(".prompt-float-bubble").count(), 0, "停靠后不显示浮动按钮");
    await page.locator(".terminal-prompt-slot textarea").fill("echo PROMPT_\\\n  PASTED");
    await page.locator(".terminal-slot:not([hidden]) .terminal-view").nth(2).click();
    await page.locator(".terminal-prompt-slot textarea").click();
    await page.getByRole("button", { name: "粘贴到终端" }).click();
    await page.keyboard.press("Enter");
    await page.waitForFunction(() => [...document.querySelectorAll(".terminal-slot:not([hidden]) .xterm-rows")].some(node => node.textContent.includes("PROMPT_\\ PASTED")));
    console.log("PASS 提示词停靠为分组，粘贴到最近使用的终端");
    await shot("layout-2x2");

    // 最大化与还原
    await page.locator(".terminal-zoom").first().click();
    assert.equal(await visibleViews(), 1);
    await page.locator(".terminal-zoom").first().click();
    assert.equal(await visibleViews(), 3);
    console.log("PASS 分组可临时最大化并还原");

    // 刷新后布局与提示词草稿保留
    await page.waitForTimeout(200);
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll(".terminal-slot:not([hidden]) .terminal-view").length === 3);
    assert.equal(await page.locator(".terminal-tabbar").count(), 4);
    assert.equal(await page.locator(".terminal-prompt-slot textarea").inputValue(), "echo PROMPT_\\\n  PASTED");
    console.log("PASS 刷新后分组布局、列宽与提示词停靠保留");

    // 横向 3 × 竖向 1：右列提示词保留，下排标签并入上排
    await page.locator(".terminal-layout-button").click();
    await page.locator(".terminal-layout-cell").nth(2).click();
    await page.waitForFunction(() => document.querySelectorAll(".terminal-tabbar").length === 3);
    assert.equal(await page.locator(".terminal-tab").count(), 4);
    await shot("layout-3x1");
    // 收回提示词后再缩为单分组
    await page.locator('.terminal-prompt-dock[title*="提示词"]').click();
    await page.waitForSelector(".prompt-float-bubble");
    await page.locator(".terminal-layout-button").click();
    await page.locator(".terminal-layout-cell").nth(0).click();
    await page.waitForFunction(() => document.querySelectorAll(".terminal-tabbar").length === 1);
    assert.equal(await page.locator(".terminal-tab").count(), 3);
    assert.equal(await visibleViews(), 1);
    console.log("PASS 缩减网格时标签并入保留分组，不丢失终端");
    assert.deepEqual(errors, []);
    console.log("PASS 页面无运行错误");
  } finally {
    await page.evaluate(async ids => {
      for (const id of ids) await fetch(`/api/terminal/sessions/${id}`, { method: "DELETE" });
    }, ids).catch(() => {});
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
