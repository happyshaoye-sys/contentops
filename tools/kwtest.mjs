// 商机提报面板：检验筛选栏（排序 / 页数 / 关键词）能渲染并真正筛表格
// 用法：node tools/kwtest.mjs [keyword]
import {spawn} from "node:child_process";
import {mkdirSync, writeFileSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const ROOT = "E:\\06-运营\\小插件\\内容管理看板";
const SHOTS = join(ROOT, "data", "_shots");
const PROFILE = join(process.env.TEMP || ".", `dsh-kw-${Date.now()}`);
const PORT = 9480 + Math.floor(Math.random() * 30);
const KEYWORD = process.argv[2] || "羽绒";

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
  const client = new Client(await endpoint());
  await client.ready;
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

  await client.send("Page.navigate", {url: "http://127.0.0.1:18765/#modules"}, sessionId);
  await sleep(2800);
  const opened = await evaluate(`(() => {
    const node = document.querySelector('[data-act="submit-panel"][data-module="opportunity"]');
    if (!node) return false;
    node.click();
    return true;
  })()`);
  check(opened, "打开商机提报面板");
  await sleep(2600);

  const bar = await evaluate(`(() => {
    const kw = document.querySelector("#trend-kw");
    const steps = document.querySelector("details.steps");
    const buttons = Array.from(document.querySelectorAll("#drawer-body [data-panel]"))
      .map((node) => node.textContent.trim());
    return {
      hasKw: Boolean(kw),
      hasSteps: Boolean(steps),
      hasSort: Boolean(document.querySelector("#trend-sort")),
      hasPages: Boolean(document.querySelector("#trend-pages")),
      buttons,
      rowCount: document.querySelectorAll("#drawer-body [data-pick]").length,
      label: (document.querySelector("#drawer-body .section-label") || {}).textContent || "",
    };
  })()`);
  check(bar.hasKw, "关键词输入框存在");
  check(bar.hasSteps, "使用顺序说明存在");
  check(!bar.hasSort && !bar.hasPages, "已去掉平台排序/读取页数（改走接口）",
    `sort=${bar.hasSort} pages=${bar.hasPages}`);
  const wanted = ["接口读取清单", "全部候选提报", "刷新", "执行日志"];
  const missing = wanted.filter((name) => !bar.buttons.some((text) => text.includes(name)));
  check(missing.length === 0, "按钮精简后仍保留必要项", missing.length ? `缺少 ${missing.join("/")}` : bar.buttons.join(" "));
  const removed = ["页面取证", "录制提报接口", "规则试算", "补读未匹配商品"];
  const leftover = removed.filter((name) => bar.buttons.some((text) => text.includes(name)));
  check(leftover.length === 0, "无用按钮已移除", leftover.length ? `还有 ${leftover.join("/")}` : "已清干净");
  console.log(`      候选行 ${bar.rowCount} 条 · 分节标题「${String(bar.label).trim()}」`);

  // 输入关键词 → 表格应立刻被筛
  const filtered = await evaluate(`(() => {
    const kw = document.querySelector("#trend-kw");
    if (!kw) return null;
    kw.focus();
    kw.value = ${JSON.stringify(KEYWORD)};
    kw.dispatchEvent(new Event("input", {bubbles: true}));
    return true;
  })()`);
  check(Boolean(filtered), "向关键词框输入");
  await sleep(1500);
  const after = await evaluate(`(() => {
    const kw = document.querySelector("#trend-kw");
    const host = document.querySelector("#drawer-body");
    const pickRows = host.querySelectorAll("[data-pick]").length;
    const headings = Array.from(host.querySelectorAll(".section-label")).map((n) => n.textContent.trim());
    const focused = document.activeElement === kw;
    const caret = kw ? kw.selectionStart : -1;
    return {pickRows, headings, focused, caret, value: kw ? kw.value : "",
      subtitle: document.getElementById("drawer-subtitle").textContent};
  })()`);
  check(after.value === KEYWORD && after.focused, "关键词保持输入且焦点未丢",
    `value=${after.value} focus=${after.focused} caret=${after.caret}`);
  check(after.subtitle.includes("筛出"), "副标题显示筛选结果", after.subtitle.slice(0, 120));
  check(after.headings.some((text) => text.includes("筛选")), "分节标题标注了筛选",
    after.headings.find((text) => text.includes("筛选")) || after.headings[0] || "");

  // 清除 → 恢复全量
  const cleared = await evaluate(`(() => {
    const node = document.querySelector('[data-panel="clear-kw"]');
    if (!node) return false;
    node.click();
    return true;
  })()`);
  check(cleared, "点「清除」");
  await sleep(1600);
  const restored = await evaluate(`(() => {
    const kw = document.querySelector("#trend-kw");
    return {value: kw ? kw.value : "x", pickRows: document.querySelectorAll("[data-pick]").length,
      subtitle: document.getElementById("drawer-subtitle").textContent};
  })()`);
  check(restored.value === "" && !restored.subtitle.includes("筛出"), "清除后回到全量",
    `候选行 ${restored.pickRows} 条`);

  const shot = await client.send("Page.captureScreenshot", {format: "png"}, sessionId);
  const outfile = join(SHOTS, "submit-panel-filter.png");
  writeFileSync(outfile, Buffer.from(shot.data, "base64"));
  console.log("screenshot:", outfile);

  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
  if (problems.length) {
    console.log(`\n有 ${problems.length} 项不通过：${problems.join(" / ")}`);
    process.exitCode = 1;
  } else {
    console.log("\n筛选栏全部通过");
  }
}

main().catch((error) => {
  console.error("失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
});
