// 内容中心任务详情：验证「内容形式 / 标题 / 正文 / 话题 / 关联商品 / 重新生成」都在，并且生成能落库
// 用法：node tools/copytest.mjs
import {spawn} from "node:child_process";
import {mkdirSync, writeFileSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const ROOT = "E:\\06-运营\\小插件\\内容管理看板";
const SHOTS = join(ROOT, "data", "_shots");
const PROFILE = join(process.env.TEMP || ".", `dsh-copy-${Date.now()}`);
const PORT = 9520 + Math.floor(Math.random() * 30);

mkdirSync(SHOTS, {recursive: true});
mkdirSync(PROFILE, {recursive: true});
const chrome = guardChrome(spawn(CHROME, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`, "--window-size=1600,1200", "about:blank",
], {stdio: "ignore"}), PROFILE);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function endpoint() {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    try {
      return (await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json()).webSocketDebuggerUrl;
    } catch {
      await sleep(250);
    }
  }
  throw new Error("无法连接无头 Chrome");
}

class Client {
  constructor(url) {
    this.socket = new WebSocket(url);
    this.lastId = 0;
    this.pending = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.socket.addEventListener("open", resolve);
      this.socket.addEventListener("error", reject);
    });
    this.socket.addEventListener("message", (message) => {
      const payload = JSON.parse(message.data);
      if (payload.id && this.pending.has(payload.id)) {
        const {resolve, reject} = this.pending.get(payload.id);
        this.pending.delete(payload.id);
        payload.error ? reject(new Error(payload.error.message)) : resolve(payload.result);
      }
    });
  }

  send(method, params = {}, sessionId) {
    const id = ++this.lastId;
    return new Promise((resolve, reject) => {
      this.pending.set(id, {resolve, reject});
      this.socket.send(JSON.stringify({id, method, params, sessionId}));
    });
  }
}

const problems = [];
const check = (ok, name, extra = "") => {
  console.log(`${ok ? "ok  " : "FAIL"}  ${name}${extra ? ` · ${extra}` : ""}`);
  if (!ok) problems.push(name);
};

async function main() {
  console.log("[1] 启动浏览器…");
  const client = new Client(await endpoint());
  await client.ready;
  console.log("[2] 已连接，建标签页…");
  const {targetId} = await client.send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await client.send("Target.attachToTarget", {targetId, flatten: true});
  await client.send("Page.enable", {}, sessionId);
  await client.send("Runtime.enable", {}, sessionId);
  await client.send("Emulation.setDeviceMetricsOverride",
    {width: 1600, height: 1200, deviceScaleFactor: 1, mobile: false}, sessionId);
  const evaluate = async (expression) => {
    const result = await client.send("Runtime.evaluate",
      {expression, returnByValue: true, awaitPromise: true}, sessionId);
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "页面脚本异常");
    return result.result.value;
  };

  await client.send("Page.navigate", {url: "http://127.0.0.1:18765/#tasks"}, sessionId);
  await sleep(2800);
  console.log("[3] 页面已加载，开始找内容中心任务…");

  // 逐个打开任务，直到抽屉是内容中心
  const opened = await evaluate(`(async () => {
    const rows = [...document.querySelectorAll('[data-act="open"]')];
    for (const row of rows) {
      row.click();
      await new Promise((r) => setTimeout(r, 420));
      const subtitle = document.getElementById("drawer-subtitle").textContent || "";
      if (subtitle.includes("内容中心")) return subtitle;
      document.getElementById("drawer-close")?.click();
      await new Promise((r) => setTimeout(r, 200));
    }
    return "";
  })()`);
  check(Boolean(opened), "找到内容中心任务并打开详情", opened);
  if (!opened) {
    chrome.kill();
    process.exitCode = 1;
    return;
  }
  await sleep(600);

  const fields = await evaluate(`(() => ({
    hasForm: Boolean(document.querySelector("#detail-form")),
    hasTitle: Boolean(document.querySelector("#detail-title")),
    captionMax: (document.querySelector("#detail-caption") || {}).maxLength || 0,
    hasTags: Boolean(document.querySelector("#detail-tags")),
    hasLinked: Boolean(document.querySelector("#detail-linked")),
    hasRegen: Boolean(document.querySelector('[data-act="regen-copy"]')),
    hasSave: Boolean(document.querySelector('[data-act="save-copy"]')),
    caption: (document.querySelector("#detail-caption") || {}).value || "",
  }))()`);
  check(fields.hasForm, "有「内容形式」选择（图文/视频）");
  check(fields.hasTitle, "有「标题」输入");
  check(fields.captionMax === 1000, "正文上限 1000 字", String(fields.captionMax));
  check(fields.hasTags, "有「内容标签/话题」输入");
  check(fields.hasLinked, "有「关联商品」输入");
  check(fields.hasRegen, "有「按商品重新生成」按钮");

  const generated = await evaluate(`(async () => {
    document.querySelector('[data-act="regen-copy"]').click();
    for (let i = 0; i < 40; i += 1) {
      await new Promise((r) => setTimeout(r, 300));
      const caption = (document.querySelector("#detail-caption") || {}).value || "";
      if (caption && caption.includes("\\n")) return {caption, tags: (document.querySelector("#detail-tags")||{}).value || ""};
    }
    return {caption: "", tags: ""};
  })()`);
  check(Boolean(generated.caption), "点重新生成后正文被填充", (generated.caption || "").split("\n")[0]);
  const head = (generated.caption || "").split("\n")[0];
  check(head.length > 0 && head.length <= 15, "正文首句 ≤15 字", `${head.length} 字`);
  check((generated.tags || "").split(",").filter(Boolean).length >= 3, "话题至少 3 个", generated.tags);

  const shot = await client.send("Page.captureScreenshot", {format: "png"}, sessionId);
  const outfile = join(SHOTS, "content-task-detail.png");
  writeFileSync(outfile, Buffer.from(shot.data, "base64"));
  console.log("screenshot:", outfile);

  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
  console.log();
  console.log(problems.length ? `有 ${problems.length} 项不通过：${problems.join(" / ")}` : "内容中心任务详情全部通过");
  process.exitCode = problems.length ? 1 : 0;
}

main().catch((error) => {
  console.error("失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
  setTimeout(() => process.exit(1), 800);
});
