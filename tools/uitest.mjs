// 无头 Chrome 冒烟测试：渲染每个路由，收集控制台错误并截图。
// 用法：node tools/uitest.mjs [route...]
import {spawn} from "node:child_process";
import {mkdirSync, writeFileSync, existsSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const ROOT = "E:\\06-运营\\小插件\\内容管理看板";
const SHOTS = join(ROOT, "data", "_shots");
const PROFILE = join(process.env.TEMP || ".", `dsh-cdp-profile-${Date.now()}`);
const PORT = 9333;
const ROUTES = process.argv.slice(2).length
  ? process.argv.slice(2)
  : ["overview", "tasks", "outputs", "materials", "publish", "channels", "specs", "readiness", "modules", "insights", "settings"];

mkdirSync(SHOTS, {recursive: true});
mkdirSync(PROFILE, {recursive: true});

const chrome = guardChrome(spawn(CHROME, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
  "--hide-scrollbars", "--mute-audio", `--remote-debugging-port=${PORT}`,
  `--user-data-dir=${PROFILE}`, "--window-size=1600,1100",
  "about:blank",
], {stdio: "ignore"}), PROFILE);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function endpoint() {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      const payload = await response.json();
      return payload.webSocketDebuggerUrl;
    } catch {
      await sleep(250);
    }
  }
  throw new Error("无法连接无头 Chrome 调试端口");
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

function collectProblems(events) {
  const problems = [];
  for (const event of events) {
    if (event.method === "Runtime.exceptionThrown") {
      const detail = event.params.exceptionDetails;
      problems.push(`异常: ${detail.exception?.description || detail.text} @${detail.url || ""}:${detail.lineNumber ?? ""}`);
    }
    if (event.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(event.params.type)) {
      const text = event.params.args.map((arg) => arg.value ?? arg.description ?? "").join(" ");
      if (text && !/favicon|DevTools/.test(text)) problems.push(`控制台${event.params.type}: ${text.slice(0, 300)}`);
    }
    if (event.method === "Log.entryAdded" && event.params.entry.level === "error") {
      problems.push(`日志: ${String(event.params.entry.text).slice(0, 200)}`);
    }
    if (event.method === "Network.loadingFailed" && !event.params.canceled) {
      problems.push(`资源加载失败: ${event.params.errorText}`);
    }
  }
  return problems;
}

async function main() {
  const wsUrl = await endpoint();
  const client = new Client(wsUrl);
  await client.ready;
  const {targetId} = await client.send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await client.send("Target.attachToTarget", {targetId, flatten: true});
  await client.send("Page.enable", {}, sessionId);
  await client.send("Runtime.enable", {}, sessionId);
  await client.send("Log.enable", {}, sessionId);
  await client.send("Network.enable", {}, sessionId);
  await client.send("Emulation.setDeviceMetricsOverride",
    {width: 1600, height: 1100, deviceScaleFactor: 1, mobile: false}, sessionId);

  const summary = [];
  for (const route of ROUTES) {
    client.events.length = 0;
    await client.send("Page.navigate", {url: `http://127.0.0.1:18765/#${route}`}, sessionId);
    await sleep(2600);
    const result = await client.send("Runtime.evaluate", {
      expression: `(() => {
        const view = document.getElementById("view");
        const title = document.getElementById("view-title")?.textContent || "";
        const html = view ? view.innerHTML : "";
        return JSON.stringify({
          title,
          length: html.length,
          fail: /加载失败/.test(html),
          text: (view?.innerText || "").slice(0, 160),
          nodes: view ? view.querySelectorAll("*").length : 0,
        });
      })()`,
      returnByValue: true,
    }, sessionId);
    const metrics = JSON.parse(result.result.value);
    const shot = await client.send("Page.captureScreenshot", {format: "png"}, sessionId);
    const file = join(SHOTS, `${route}.png`);
    writeFileSync(file, Buffer.from(shot.data, "base64"));
    const problems = collectProblems(client.events);
    summary.push({route, ...metrics, problems});
    console.log(`${route.padEnd(11)} nodes=${String(metrics.nodes).padEnd(5)} len=${String(metrics.length).padEnd(6)} fail=${metrics.fail ? "YES" : "no "} problems=${problems.length}`);
    for (const problem of problems.slice(0, 6)) console.log(`    - ${problem}`);
    console.log(`    ${metrics.text.replace(/\s+/g, " ").slice(0, 120)}`);
  }

  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
  const broken = summary.filter((item) => item.fail || item.problems.length || item.nodes < 20);
  writeFileSync(join(SHOTS, "report.json"), JSON.stringify(summary, null, 2), "utf8");
  console.log(broken.length ? `\n需要处理 ${broken.length} 个路由：${broken.map((item) => item.route).join(", ")}` : "\n全部路由渲染正常");
}

main().catch((error) => {
  console.error("测试失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
});
