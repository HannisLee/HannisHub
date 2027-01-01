// 使用临时目录和模拟 CLI 验证独立修复、Hub 重启重连、免登录分段续传。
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
  const work = fs.mkdtempSync(path.join(os.tmpdir(), "hub-jasna-"));
  const settings = path.join(work, "settings.json");
  const cli = path.join(work, "fake-cli");
  const env = {
    ...process.env,
    HOME: work,
    PYTHONPATH: root,
    HANNISHUB_DB_PATH: path.join(work, "test.db"),
    HANNISHUB_JASNA_SETTINGS_PATH: settings,
    HANNISHUB_JASNA_SOCKET: path.join(work, "tasks.sock"),
    HANNISHUB_TEST_EXTERNAL_TERMINAL: "1",
  };
  const probe = net.createServer();
  probe.listen(0, "127.0.0.1");
  await once(probe, "listening");
  const port = probe.address().port;
  await new Promise((resolve) => probe.close(resolve));
  // 页面和内网域名不同，内网页面没有 Hub 登录会话。
  require("node:dns").setDefaultResultOrder("ipv4first");
  const origin = "http://localhost:" + port;
  const api = origin + "/api/jasna";
  const run = (args) => spawn(python, args, { cwd: root, env, stdio: "inherit" });
  async function stop(proc) {
    if (!proc || proc.exitCode !== null || proc.signalCode !== null) return;
    const exit = once(proc, "exit");
    proc.kill("SIGTERM");
    await exit;
  }
  let hub, worker, dispatcher, browser;
  async function startHub() {
    // 仅在隔离进程中用回环接口模拟办公室网络，临时 Hub 不对外监听。
    hub = run([
      "-c",
      `import ipaddress,runpy
from server import jasna_links
jasna_links._PRIVATE = (ipaddress.ip_network("127.0.0.0/8"),)
jasna_links._lan_origin = lambda request: "http://127.0.0.1:" + str(request.scope["server"][1])
runpy.run_path("scripts/e2e/launch_test_hub.py",run_name="__main__")`,
      work,
      String(port),
    ]);
    for (let i = 0; i < 150; i++) {
      if (hub.exitCode !== null) throw Error("临时 Hub 启动失败");
      if ((await fetch(origin + "/api/auth/status").catch(() => null))?.ok) return;
      await delay(100);
    }
    throw Error("临时 Hub 未就绪");
  }
  try {
    const sample = path.join(work, "sample.mp4");
    execFileSync("ffmpeg", ["-loglevel", "error", "-f", "lavfi", "-i", "color=s=32x32:d=0.2", "-c:v", "mpeg4", sample]);
    const expected = fs.readFileSync(sample);
    fs.writeFileSync(
      cli,
      `#!/usr/bin/env python3
import pathlib,sys,time,os
if "--input" not in sys.argv:
    print("activated")
    sys.exit(0)
with open("runs","a") as file:
    print(os.getpid(),file=file)
print("LTX 2/4 restore: 40%",flush=True)
for _ in range(600):
    if pathlib.Path("finish").exists():
        break
    time.sleep(.1)
else:
    sys.exit(1)
pathlib.Path(sys.argv[sys.argv.index("--output")+1]).write_bytes(pathlib.Path("sample.mp4").read_bytes())
`,
      { mode: 0o700 },
    );
    execFileSync(
      python,
      [
        "-c",
        `from core import auth
import os,pathlib
auth.SETTINGS_PATH=pathlib.Path(os.environ["HANNISHUB_JASNA_SETTINGS_PATH"])
auth.configure_admin("lihan","e2e-test-pass-123")
auth.update_settings_section("jasna",{"binary_path":str(auth.SETTINGS_PATH.parent/"fake-cli"),"delete_source":True})`,
      ],
      { env, cwd: root },
    );
    worker = run(["-m", "server.jasna_service"]);
    await startHub();
    dispatcher = run(["-m", "server.jasna_queue"]);
    browser = await chromium.launch({ executablePath: process.env.CHROME || "/usr/bin/google-chrome" });
    const context = await browser.newContext({
      viewport: { width: 1400, height: 1100 },
      permissions: ["clipboard-read", "clipboard-write"],
    });
    const page = await context.newPage();
    page.setDefaultTimeout(15000);
    const login = await page.request.post(origin + "/api/auth/login", {
      headers: { Origin: origin },
      data: { username: "lihan", password: "e2e-test-pass-123" },
    });
    assert.equal(login.status(), 200);
    await page.goto(origin + "/jasna");
    const queue = page.locator(".js-queue");
    await queue.getByText(/服务器磁盘剩余 [0-9]/).waitFor();
    await queue
      .locator('input[type="file"]')
      .first()
      .setInputFiles({ name: "测试 #1 + 100%25.MP4", mimeType: "video/mp4", buffer: Buffer.from("ORIGINAL") });
    const library = page.locator(".js-library");
    const enqueue = page.getByTitle("加入队列", { exact: true });
    // 首个文件自动开始修复，无需勾选或点击入队。
    await queue.getByText("35%", { exact: true }).waitFor();
    const tasks = async () => (await (await page.request.get(api + "/tasks")).json()).tasks;
    const [task] = await tasks();
    assert.equal(task.status, "running");
    const runs = () => fs.readFileSync(path.join(work, "runs"), "utf8").trim().split("\n");
    const pid = Number(runs()[0]);
    await stop(hub);
    await page.getByText(/正在重新连接 Hub/).waitFor();
    process.kill(pid, 0);
    await startHub();
    assert.equal((await tasks())[0].id, task.id);
    await page.getByText(/正在重新连接 Hub/).waitFor({ state: "detached" });
    assert.equal(
      (
        await page.request.post(api + "/tasks", {
          headers: { Origin: origin },
          data: { config: { input: task.input } },
        })
      ).status(),
      400,
    );
    // 修复期间继续上传，按上传顺序排队。
    const upload = queue.locator('input[type="file"]').first();
    await upload.setInputFiles(
      ["第二个.mp4", "不处理.mp4"].map((name) => ({ name, mimeType: "video/mp4", buffer: Buffer.from("NEXT") })),
    );
    // 整批重选：修复中的、已上传的都跳过，只新增没传过的；同名但大小不同仍会上传。
    const dispatch = queue.locator(".js-dispatch");
    await dispatch.getByText("不处理.mp4").waitFor();
    const waiting = async () => (await (await page.request.get(api + "/tasks")).json()).queue;
    assert.deepEqual((await waiting()).map((item) => path.basename(item.input)), ["第二个.mp4", "不处理.mp4"]);
    // 拖动等待项到队首后按新顺序保存，再用键盘移回。
    const names = async () => (await waiting()).map((item) => path.basename(item.input));
    async function expectOrder(expected) {
      for (let i = 0; i < 50 && (await names()).join() !== expected.join(); i++) await delay(100);
      assert.deepEqual(await names(), expected);
    }
    const row = (name) => dispatch.locator(".js-wait").filter({ hasText: name });
    const from = await row("不处理.mp4").locator(".js-grip").boundingBox();
    const to = await row("第二个.mp4").boundingBox();
    await page.mouse.move(from.x + 5, from.y + 5);
    await page.mouse.down();
    await page.mouse.move(to.x + 20, to.y + 4, { steps: 5 });
    await dispatch.locator('[data-mark="before"]').waitFor();
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + ".drag.png" });
    await page.mouse.up();
    await expectOrder(["不处理.mp4", "第二个.mp4"]);
    await row("不处理.mp4").locator(".js-grip").press("ArrowDown");
    await expectOrder(["第二个.mp4", "不处理.mp4"]);
    // 置顶按钮把等待项移到最前，队首不可再置顶，等待项不再提供移出按钮。
    await row("不处理.mp4").getByText("置顶").click();
    await expectOrder(["不处理.mp4", "第二个.mp4"]);
    await page.waitForFunction(() => document.querySelector(".js-wait")?.textContent.includes("不处理.mp4"));
    assert.ok(await row("不处理.mp4").getByText("置顶").isDisabled());
    await row("第二个.mp4").getByText("置顶").click();
    await expectOrder(["第二个.mp4", "不处理.mp4"]);
    assert.equal(await dispatch.getByText("移出").count(), 0);
    // 两区默认各占约一半，可分别占满或收起。
    const height = async (selector) => (await queue.locator(selector).boundingBox()).height;
    assert.ok(Math.abs((await height(".js-dispatch")) - (await height(".js-files"))) < 3);
    const half = await height(".js-dispatch");
    await dispatch.getByText("展开全高").click();
    assert.ok((await height(".js-dispatch")) > half * 1.6);
    assert.ok(!(await library.isVisible()));
    await dispatch.getByText("恢复半高").click();
    await dispatch.getByRole("button", { name: /^处理队列/ }).click();
    assert.ok((await height(".js-files")) > half * 1.6);
    assert.ok(!(await row("第二个.mp4").isVisible()));
    await dispatch.getByRole("button", { name: /^处理队列/ }).click();
    // 分隔条可拖动，刷新后保留宽度，双击恢复默认。
    const splitter = page.locator(".js-splitter");
    const columns = async () => (await queue.boundingBox()).width;
    const standard = await columns();
    async function dragSplitter(x) {
      const bar = await splitter.boundingBox();
      await page.mouse.move(bar.x + 3, bar.y + 300);
      await page.mouse.down();
      await page.mouse.move(bar.x + 3 + x, bar.y + 300, { steps: 4 });
      await page.mouse.up();
    }
    await dragSplitter(-200);
    assert.ok(Math.abs((await columns()) - standard + 200) < 6);
    await dragSplitter(900);
    assert.ok((await page.locator(".js-options").boundingBox()).width >= 210);
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + ".wide.png" });
    const wide = await columns();
    await page.reload();
    await row("第二个.mp4").waitFor();
    assert.equal(await columns(), wide);
    await splitter.dblclick();
    assert.equal(await columns(), standard);
    // 半屏窗口默认左 65%，右侧各页改用紧凑排版且不横向溢出。
    await page.setViewportSize({ width: 960, height: 1000 });
    const area = (await page.locator(".js-client").boundingBox()).width;
    assert.ok(Math.abs((await columns()) / area - 0.65) < 0.01);
    const options = page.locator(".js-options");
    await options.and(page.locator("[data-narrow]")).waitFor();
    for (const tab of ["检测", "放大", "输出", "图片", "模型"]) {
      await options.locator(".js-segments").getByText(tab, { exact: true }).click();
      const extra = await options.evaluate((e) => e.scrollWidth - e.clientWidth);
      assert.ok(extra <= 0, tab + " 页横向溢出 " + extra);
      if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + ".half-" + tab + ".png" });
    }
    await page.setViewportSize({ width: 1400, height: 1100 });
    assert.equal(await queue.getByText(/服务器路径|输出设置/).count(), 0);
    // 文件拖到任意一区都会进入上传检查。
    for (const area of [row("第二个.mp4"), queue.locator(".js-files .js-pane-body")]) {
      const data = await page.evaluateHandle(() => {
        const transfer = new DataTransfer();
        transfer.items.add(new File(["NEXT"], "第二个.mp4", { type: "video/mp4" }));
        return transfer;
      });
      const checked = page.waitForResponse(api + "/uploads/check");
      await area.dispatchEvent("dragover", { dataTransfer: data });
      await queue.and(page.locator("[data-dropping]")).waitFor();
      await area.dispatchEvent("drop", { dataTransfer: data });
      assert.deepEqual((await (await checked).json()).duplicates, [true]);
    }
    // 模拟自动入队失败，已上传的文件仍能手动入队。
    await page.route(api + "/queue", (route) => route.fulfill({ status: 400, json: { detail: "模拟拒绝" } }));
    const video = (name, content) => ({ name, mimeType: "video/mp4", buffer: Buffer.from(content) });
    await upload.setInputFiles([
      video("测试 #1 + 100%25.MP4", "ORIGINAL"),
      video("第二个.mp4", "NEXT"),
      video("不处理.mp4", "NEXT"),
      video("新增.mp4", "NEW"),
    ]);
    await page.getByText("已跳过 3 个已上传过的文件，新增 1 个").waitFor();
    await library.getByRole("checkbox", { name: "新增.mp4" }).waitFor();
    await page.getByText(/自动入队失败/).waitFor();
    await upload.setInputFiles([video("新增.mp4", "NEW")]);
    await page.getByText("已跳过 1 个已上传过的文件，新增 0 个").waitFor();
    await upload.setInputFiles([video("新增.mp4", "CHANGED")]);
    await page.waitForFunction(() => document.querySelectorAll(".js-library .js-item").length === 2);
    assert.equal((await waiting()).length, 2);
    await page.unroute(api + "/queue");
    await library.getByRole("checkbox", { name: "新增.mp4" }).first().check();
    await enqueue.click();
    await row("新增.mp4").waitFor();
    for (const item of await waiting()) {
      if (item.input.endsWith("第二个.mp4")) continue;
      const removed = await page.request.delete(api + "/queue/" + item.id, { headers: { Origin: origin } });
      assert.equal(removed.status(), 200);
    }
    await library.getByRole("checkbox", { name: "不处理.mp4" }).waitFor();
    await page.reload();
    await dispatch.getByText("第二个.mp4").waitFor();
    await queue.getByText("35%", { exact: true }).waitFor();
    assert.deepEqual(runs(), [String(pid)]);
    // 浏览器离开，Hub 也处于停止状态，第二项仍应被独立调度器执行。
    await page.goto("about:blank");
    await stop(hub);
    fs.writeFileSync(path.join(work, "finish"), "");
    for (let i = 0; i < 100 && runs().length < 2; i++) await delay(100);
    assert.equal(runs().length, 2);
    await startHub();
    const [second, initial] = await tasks();
    assert.equal(initial.id, task.id);
    assert.ok(second.input.endsWith("第二个.mp4"));
    assert.ok(second.created_at >= initial.finished_at);
    assert.ok(second.downloadable && initial.downloadable);
    await page.goto(origin + "/jasna");
    const card = page.locator(".js-library .js-item").filter({ hasText: "测试 #1" });
    await card.getByText("修复完成", { exact: true }).waitFor();
    assert.equal(await card.count(), 1);
    const group = (name) => library.locator(".js-copy-group").filter({ hasText: name });
    async function copyDirectLink() {
      const [issued] = await Promise.all([
        page.waitForResponse((response) => response.url() === api + "/download-links"),
        card.getByRole("button", { name: "复制外网直链", exact: true }).click(),
      ]);
      assert.equal(issued.status(), 200);
      const data = await issued.json();
      const link = origin + data.path;
      await queue
        .getByRole("status")
        .filter({ hasText: "外网直链已复制" })
        .waitFor();
      await page.waitForFunction(async (expected) => (await navigator.clipboard.readText()) === expected, link);
      return link;
    }
    assert.equal(await library.getByText(/下载原始视频|复制原片直链/).count(), 0);
    const tools = queue.locator(".js-library-tools");
    const batch = tools.getByText("复制外网直链", { exact: true });
    assert.ok(await batch.isDisabled());
    await tools.getByText("全选", { exact: true }).click();
    await batch.click();
    await queue.getByText(/已复制 2 条外网直链，跳过 3 项/).waitFor();
    const links = (await page.evaluate(() => navigator.clipboard.readText())).split("\n");
    assert.equal(links.length, 2);
    assert.equal(new Set(links).size, 2);
    for (const link of links) assert.deepEqual(Buffer.from(await (await fetch(link)).arrayBuffer()), expected);
    // 复制后移入「已复制 1 次」并取消勾选，刷新页面仍保留次数。
    await group("已复制 1 次").waitFor();
    assert.equal(await card.count(), 0);
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT + ".groups.png" });
    await page.reload();
    await group("已复制 1 次").getByText("选中本组").click();
    await page.getByTitle("加入队列", { exact: true }).getByText("(2)").waitFor();
    await group("已复制 1 次").getByText("取消本组").click();
    await group("已复制 1 次").getByRole("button", { name: /已复制/ }).click();
    const result = await copyDirectLink();
    await group("已复制 2 次").getByRole("button", { name: /已复制/ }).click();
    assert.equal(await card.locator(".js-result-actions button").count(), 1);
    assert.equal(await queue.getByRole("button", { name: /^(下载|内网下载)$/ }).count(), 0);
    for (const link of [result, ...links]) {
      assert.equal(new URL(link).origin, origin);
      assert.ok(!new URL(link).pathname.includes("/direct/lan."));
    }
    // 保留对旧内网直链接口的回归验证。
    const response = await page.request.post(api + "/download-links", {
      headers: { Origin: origin },
      data: { task_id: initial.id, lan: true },
    });
    assert.equal(response.status(), 200);
    const data = await response.json();
    const lan = data.lan_origin + data.path;
    assert.ok(new URL(lan).pathname.includes("/direct/lan."));
    // 分别验证只取 URL 末段的下载器，以及使用响应头命名的浏览器。
    for (const [url, filename] of [
      [lan, "测试 #1 + 100%25.MP4"],
      [result, "测试 #1 + 100%25.MP4"],
    ]) {
      assert.equal(decodeURIComponent(new URL(url).pathname.split("/").pop()), filename);
      const download = page.waitForEvent("download");
      await page.evaluate((href) => {
        const anchor = document.createElement("a");
        anchor.href = href;
        anchor.click();
      }, url);
      const file = await download;
      assert.equal(file.suggestedFilename(), filename);
      assert.equal(await file.failure(), null);
    }
    assert.deepEqual(Buffer.from(await (await fetch(lan)).arrayBuffer()), expected);
    const head = await fetch(result, { method: "HEAD" });
    assert.equal(head.status, 200);
    assert.equal(head.headers.get("content-length"), String(expected.length));
    const etag = head.headers.get("etag");
    assert.ok(etag);
    async function range(bytes) {
      const res = await fetch(result, { headers: { Range: "bytes=" + bytes, "If-Range": etag } });
      assert.equal(res.status, 206);
      return Buffer.from(await res.arrayBuffer());
    }
    const first = await range("0-2");
    await stop(hub);
    await startHub();
    const rest = await Promise.all([range("3-5"), range("6-")]);
    assert.deepEqual(Buffer.concat([first, ...rest]), expected);
    // 左上角不再有添加按钮；删除需确认，成功后仅留成片，不影响其他文件。
    await page.goto(origin + "/jasna");
    // 上面的旧接口检查也签发了一条直链。
    await group("已复制 3 次").getByRole("button", { name: /已复制/ }).click();
    await card.getByText("修复完成", { exact: true }).waitFor();
    assert.equal(await queue.getByText("添加文件").count(), 0);
    assert.equal(await queue.getByTitle("添加本地文件夹").count(), 0);
    if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });
    // 成片以原名单独放在 output，原片已从 import 清理。
    assert.equal(initial.input, path.join(work, "jasna/import/测试 #1 + 100%25.MP4"));
    assert.equal(initial.output, path.join(work, "jasna/output/测试 #1 + 100%25.MP4"));
    assert.ok(!fs.existsSync(initial.input));
    assert.ok(!fs.existsSync(second.input));
    page.once("dialog", (dialog) => dialog.dismiss());
    await card.getByText("删除", { exact: true }).click();
    assert.ok(fs.existsSync(initial.output));
    let message = "";
    page.once("dialog", (dialog) => {
      message = dialog.message();
      void dialog.accept();
    });
    await card.getByText("删除", { exact: true }).click();
    await card.waitFor({ state: "detached" });
    assert.match(message, /永久删除以下 1 个文件/);
    assert.ok(!fs.existsSync(initial.output));
    assert.ok(fs.existsSync(second.output));
    await library.getByRole("checkbox", { name: "不处理.mp4" }).waitFor();
    await tools.getByText("全选", { exact: true }).click();
    page.once("dialog", (dialog) => {
      message = dialog.message();
      void dialog.accept();
    });
    await tools.getByText("删除", { exact: true }).click();
    await library.getByRole("checkbox").first().waitFor({ state: "detached" });
    assert.match(message, /永久删除以下 4 个文件/);
    assert.ok(!fs.existsSync(second.output));
    // 经 SFTP 直接放入 import 的文件自动入队，页面无需操作。
    fs.copyFileSync(sample, path.join(work, "jasna/import/直传.mp4"));
    const direct = path.join(work, "jasna/output/直传.mp4");
    for (let i = 0; i < 400 && !fs.existsSync(direct); i++) await delay(100);
    assert.deepEqual(fs.readFileSync(direct), expected);
    await card.or(library.getByText("直传.mp4")).first().waitFor({ timeout: 40000 });
    console.log("修复进程、网页重连及直链跨 Hub 重启续传验证通过");
  } finally {
    fs.writeFileSync(path.join(work, "finish"), "");
    await browser?.close();
    await stop(hub);
    await stop(dispatcher);
    await stop(worker);
    fs.rmSync(work, { recursive: true, force: true });
  }
}
main().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
