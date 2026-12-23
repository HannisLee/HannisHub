// 终端提示词浮窗端到端测试：滚动转写、停止后的整段重转写、自动复制与转英文。
// 麦克风用 Chrome 模拟音频文件，ASR 与翻译接口在浏览器侧拦截，不调用真实模型。
//
// 只连接 launch_test_hub.py 启动的测试 Hub，不要指向 8081 线上服务。用法：
//   conda activate llama-manager && python scripts/e2e/launch_test_hub.py /tmp/hub-e2e 18093 &
//   PW_CORE=<playwright-core 目录> CHROME=/usr/bin/google-chrome OUT_DIR=<可写临时目录> \
//     node scripts/e2e/prompt_voice.test.cjs
const { chromium } = require(process.env.PW_CORE);
const fs = require("fs");
const path = require("path");
const assert = require("assert/strict");

const ORIGIN = `http://127.0.0.1:${process.env.HUB_PORT || "18093"}`;
const OUT = process.env.OUT_DIR;

/** 生成 2 秒有声、1 秒静音的 16 kHz 单声道 WAV，供模拟麦克风循环播放。 */
function writeFakeSpeech(file) {
  const rate = 16000, samples = rate * 3;
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0); wav.writeUInt32LE(36 + samples * 2, 4); wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24); wav.writeUInt32LE(rate * 2, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
  wav.write("data", 36); wav.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < rate * 2; i += 1) wav.writeInt16LE(Math.round(9000 * Math.sin(i * 0.17)), 44 + i * 2);
  fs.writeFileSync(file, wav);
}

(async () => {
  const audio = path.join(OUT, "fake-speech.wav");
  writeFakeSpeech(audio);
  const browser = await chromium.launch({
    executablePath: process.env.CHROME || undefined,
    // 共享内存走 /dev/shm，不占用磁盘上的临时目录
    ignoreDefaultArgs: ["--disable-dev-shm-usage"],
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${audio}`],
  });
  let failed = false;
  try {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    await context.grantPermissions(["clipboard-read", "clipboard-write", "microphone"], { origin: ORIGIN });
    const page = await context.newPage();
    page.on("pageerror", error => { failed = true; console.log("[pageerror]", error.message); });

    let stopped = false, finalFails = false, finalSizes = [], release = () => undefined, translated = "";
    await page.route("**/prompt/api/asr/availability", route => route.fulfill({ json: { local_asr: { available: true } } }));
    await page.route("**/prompt/api/asr/realtime", async route => {
      const size = route.request().postDataBuffer().length;
      // 整段重转写包含句间静音，且在停止后发出；滚动片段最多约 2.7 秒
      if (stopped && size > 32000 * 4) {
        finalSizes.push(size);
        if (finalFails) return route.fulfill({ status: 502, json: { detail: "模拟失败" } });
        await new Promise(resolve => { release = resolve; });
        return route.fulfill({ json: { text: "完整转写结果", engine: "local" } });
      }
      return route.fulfill({ json: { text: "滚动", engine: "local" } });
    });
    await page.route("**/prompt/api/translate", route => {
      translated = route.request().postDataJSON().content;
      return route.fulfill({ json: { content: "Final transcript", model: "mock" } });
    });

    await page.goto(`${ORIGIN}/login`);
    assert.equal(await page.evaluate(async () => (await fetch("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "lihan", password: "e2e-test-pass-123" }),
    })).status), 200);
    await page.goto(`${ORIGIN}/terminal`);
    await page.click(".prompt-float-bubble");
    const input = page.locator(".prompt-float-input");
    const button = name => page.locator(".prompt-float-actions").getByRole("button", { name, exact: true });
    const status = page.locator(".prompt-float-status");
    const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
    const waitText = async (locator, text) => {
      await locator.filter({ hasText: text }).waitFor({ timeout: 10000 });
    };
    const waitValue = (pattern) => page.waitForFunction(source => new RegExp(source).test(document.querySelector(".prompt-float-input").value), pattern, { timeout: 15000 });

    const labels = await page.locator(".prompt-float-actions button").allTextContents();
    assert.equal(labels.indexOf("转英文") + 1, labels.indexOf("语音"), "转英文应紧挨语音左侧");
    await page.evaluate(() => navigator.clipboard.writeText("原剪贴板"));

    // 滚动阶段：文本可见，但任何方式都不能复制
    await input.fill("前文");
    await button("语音").click();
    await waitValue("滚动");
    await page.waitForTimeout(6000);
    for (const name of ["复制", "转英文", "归档", "删除"]) assert.ok(await button(name).isDisabled(), name);
    await input.focus();
    await page.keyboard.press("Control+A");
    await page.keyboard.press("Control+C");
    await page.keyboard.press("Control+Enter");
    assert.equal(await clipboard(), "原剪贴板");
    console.log("PASS 滚动文本不可复制");

    // 停止后重转写期间仍锁定；完成后替换文本并自动复制
    stopped = true;
    await button("停止").click();
    await waitText(status, "正在完整转写");
    await page.waitForTimeout(500);
    await input.focus();
    await page.keyboard.press("Control+A");
    await page.keyboard.press("Control+C");
    assert.ok(await button("复制").isDisabled());
    assert.match(await input.inputValue(), /滚动/);
    if (process.env.SHOT) await page.screenshot({ path: path.join(OUT, "finalizing.png") });
    release();
    await waitText(status, "已复制");
    assert.equal(await input.inputValue(), "前文\n完整转写结果");
    assert.equal(await clipboard(), "前文 完整转写结果");
    assert.ok(finalSizes[0] > 32000 * 5, `应提交整段录音，实际 ${finalSizes[0]} 字节`);
    console.log("PASS 整段重转写替换文本并自动复制");

    await button("转英文").click();
    await waitText(status, "已转成英文");
    assert.equal(translated, "前文\n完整转写结果");
    assert.equal(await input.inputValue(), "Final transcript");
    if (process.env.SHOT) await page.screenshot({ path: path.join(OUT, "translated.png") });
    await button("还原").click();
    assert.equal(await input.inputValue(), "前文\n完整转写结果");
    await button("转英文").waitFor();
    console.log("PASS 转英文与还原");

    await button("删除").click();
    assert.equal(await input.inputValue(), "");
    assert.equal(await page.evaluate(() => localStorage.getItem("hannishub_prompt_float_draft")), null);
    await button("恢复").click();
    assert.equal(await input.inputValue(), "前文\n完整转写结果");
    if (process.env.SHOT) {
      await page.locator(".prompt-float-panel").screenshot({ path: path.join(OUT, "desktop.png") });
      await page.setViewportSize({ width: 360, height: 740 });
      await page.waitForTimeout(500);
      if (!await page.locator(".prompt-float-panel").isVisible()) await page.click(".prompt-float-bubble");
      await page.locator(".prompt-float-panel").screenshot({ path: path.join(OUT, "mobile.png") });
      await page.setViewportSize({ width: 1280, height: 800 });
    }
    console.log("PASS 删除与恢复");

    // 重转写失败：重试一次后保留滚动文本，不动剪贴板，并恢复手动复制
    finalFails = true; stopped = false; finalSizes = [];
    await page.evaluate(() => navigator.clipboard.writeText("原剪贴板"));
    await input.fill("");
    await button("语音").click();
    await waitValue("滚动");
    await page.waitForTimeout(6000);
    stopped = true;
    await button("停止").click();
    await waitText(status, "完整转写失败");
    assert.equal(finalSizes.length, 2);
    assert.match(await input.inputValue(), /^(滚动)+$/);
    assert.equal(await clipboard(), "原剪贴板");
    assert.ok(await button("复制").isEnabled());
    console.log("PASS 重转写失败时保留滚动文本");
  } finally {
    await browser.close();
  }
  if (failed) throw new Error("页面出现未捕获异常");
})().catch(error => { console.error("FAIL", error); process.exit(1); });
