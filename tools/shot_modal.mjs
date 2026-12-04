// 打开「新建生产任务」弹窗并截图，用于检查快速建单界面。
// 用法：node tools/shot_modal.mjs [outfile]
import {spawn} from "node:child_process";
import {mkdirSync, writeFileSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const ROOT = "E:\\06-运营\\小插件\\内容管理看板";
const SHOTS = join(ROOT, "data", "_shots");
const PROFILE = join(process.env.TEMP || ".", `dsh-modal-${Date.now()}`);
const PORT = 9380 + Math.floor(Math.random() * 30);
const target = process.argv[2] || join(SHOTS, "create-task.png");

mkdirSync(SHOTS, {recursive: true});
mkdirSync(PROFILE, {recursive: true});
const chrome = guardChrome(spawn(CHROME, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`, "--window-size=1600,1150", "about:blank",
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
    this.events = [];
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
      } else if (payload.method) {
        this.events.push(payload);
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

async function main() {
  const client = new Client(await endpoint());
  await client.ready;
  const {targetId} = await client.send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await client.send("Target.attachToTarget", {targetId, flatten: true});
  await client.send("Page.enable", {}, sessionId);
  await client.send("Runtime.enable", {}, sessionId);
  await client.send("Emulation.setDeviceMetricsOverride",
    {width: 1600, height: 1150, deviceScaleFactor: 1, mobile: false}, sessionId);
  await client.send("Page.navigate", {url: "http://127.0.0.1:18765/#tasks"}, sessionId);
  await sleep(2600);
  await client.send("Runtime.evaluate", {
    expression: `document.querySelector('[data-act="new"]')?.click() ?? null`,
  }, sessionId);
  await sleep(1600);
  // 演示用：把商品 ID 填进去，让摘要与位置多选看起来是真实使用状态
  await client.send("Runtime.evaluate", {
    expression: `(() => {
      const ids = document.getElementById("new-ids");
      if (ids) ids.value = "1103531436442\\n1103060244846";
      const guang = document.querySelector('#new-position [data-value="guangguang"]');
      if (guang) guang.click();
      return true;
    })()`,
  }, sessionId);
  await sleep(700);
  const shot = await client.send("Page.captureScreenshot", {format: "png"}, sessionId);
  writeFileSync(target, Buffer.from(shot.data, "base64"));
  const errors = client.events
    .filter((event) => event.method === "Runtime.consoleAPICalled" && event.params.type === "error")
    .map((event) => event.params.args.map((arg) => arg.value ?? arg.description ?? "").join(" "));
  console.log(`screenshot: ${target}`);
  console.log(errors.length ? `console errors:\n${errors.join("\n").slice(0, 600)}` : "console errors: 无");
  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
}

main().catch((error) => {
  console.error("失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
});
