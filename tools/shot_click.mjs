// 通用：打开某路由 → 点击某元素 → 截图（用于检查抽屉/弹层）
// 用法：node tools/shot_click.mjs <route> <selector> <outfile> [waitMs]
import {spawn} from "node:child_process";
import {mkdirSync, writeFileSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const ROOT = "E:\\06-运营\\小插件\\内容管理看板";
const SHOTS = join(ROOT, "data", "_shots");
const PROFILE = join(process.env.TEMP || ".", `dsh-click-shot-${Date.now()}`);
const PORT = 9420 + Math.floor(Math.random() * 40);
const [route = "modules", selector = '[data-act="submit-panel"]',
  outfile = join(SHOTS, "shot.png"), waitMs = "2500"] = process.argv.slice(2);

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
  await client.send("Page.navigate", {url: `http://127.0.0.1:18765/#${route}`}, sessionId);
  await sleep(2600);
  const clicked = await client.send("Runtime.evaluate", {
    expression: `(() => { const node = document.querySelector(${JSON.stringify(selector)});
      if (!node) return false; node.click(); return true; })()`,
    returnByValue: true,
  }, sessionId);
  console.log("clicked:", clicked.result.value);
  await sleep(Number(waitMs));
  const shot = await client.send("Page.captureScreenshot", {format: "png"}, sessionId);
  writeFileSync(outfile, Buffer.from(shot.data, "base64"));
  console.log("screenshot:", outfile);
  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
}

main().catch((error) => {
  console.error("失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
});
