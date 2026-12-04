// 交互冒烟套件：对每个视图的主要动作做真实点击，捕获异常与 toast。
// 用法：node tools/clicktest.mjs            跑全部用例
//       node tools/clicktest.mjs specs      只跑某个视图
import {spawn} from "node:child_process";
import {mkdirSync, rmSync} from "node:fs";
import {join} from "node:path";
import {guardChrome} from "./chrome_guard.mjs";

const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const PROFILE = join(process.env.TEMP || ".", `dsh-click-${Date.now()}`);
const PORT = 9334 + Math.floor(Math.random() * 40);
const only = process.argv[2] || "";

// 只做「无副作用或可回滚」的动作：查询、切换筛选、开关面板、保存同样数值。
const CASES = [
  {route: "overview", name: "总览：跳到任务视图", selector: '[data-goto="tasks"]', expectNavigate: "#tasks", fresh: true},
  {route: "overview", name: "总览：告警全部已读", selector: '[data-act="ack-all"]'},
  {route: "tasks", name: "任务：状态分段切换", selector: '[data-status="active"]', fresh: true},
  {route: "tasks", name: "任务：打开详情抽屉", selector: '[data-act="open"]', fresh: true, expect: "drawer"},
  {route: "outputs", name: "成片：预览", selector: '[data-act="preview"], [data-act="detail"]', fresh: true, expect: "drawer", optional: true},
  {route: "materials", name: "素材：来源级别筛选", selector: "[data-level]", fresh: true},
  {route: "publish", name: "发布：刷新队列", selector: '[data-act="refresh-queue"], [data-act="refresh"]', fresh: true, optional: true},
  {route: "channels", name: "通道：恢复（取消确认）", selector: '[data-act="close"]', fresh: true, expect: "modal"},
  {route: "specs", name: "规格：保存同一组取值", selector: '[data-act="save"]', fresh: true, expectToast: "已保存"},
  {route: "readiness", name: "准入：保存当前结论", selector: '[data-act="save"]', fresh: true, snapshotReadiness: true},
  {route: "readiness", name: "准入：一键降级留证", selector: '[data-act="quick-downgrade"]', fresh: true, expectToast: "已标为降级并留证", snapshotReadiness: true},
  {route: "modules", name: "五大模块：任务速览", selector: '[data-act="peek"]', fresh: true, expect: "drawer"},
  {route: "modules", name: "五大模块：打开提报面板", selector: '[data-act="submit-panel"]', fresh: true, expect: "drawer"},
  {route: "modules", name: "五大模块：商机发现→准入检查", selector: '[data-act="readiness"][data-module="opportunity"]', fresh: true, expectHash: "#readiness", expectModule: "opportunity"},
  {route: "insights", name: "成本：无行内动作（仅渲染）", selector: null},
  {route: "settings", name: "设置：保存阈值", selector: '[data-act="save-settings"]', fresh: true, expectToast: "已", optional: true},
];

// 需要「先打开抽屉再点动作」的用例（抽屉内按钮用自己的委托，不走 guard）。
const STEPS = [
  {
    route: "tasks", name: "任务抽屉：保存内容与标签", expectToast: "内容已保存",
    steps: ['[data-act="open"]', "#drawer-body [data-act=\"save-copy\"]"],
  },
];

mkdirSync(PROFILE, {recursive: true});
const chrome = guardChrome(spawn(CHROME, [
  "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
  `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`, "--window-size=1600,1200", "about:blank",
], {stdio: "ignore"}), PROFILE);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function endpoint() {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      return (await response.json()).webSocketDebuggerUrl;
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

async function evaluate(client, sessionId, expression) {
  const result = await client.send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true}, sessionId);
  return result.result?.value;
}

async function main() {
  const client = new Client(await endpoint());
  await client.ready;
  const {targetId} = await client.send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await client.send("Target.attachToTarget", {targetId, flatten: true});
  await client.send("Page.enable", {}, sessionId);
  await client.send("Runtime.enable", {}, sessionId);
  await client.send("Log.enable", {}, sessionId);

  const cases = CASES.filter((item) => !only || item.route === only);
  const stepCases = STEPS.filter((item) => !only || item.route === only);
  const failures = [];

  for (const testCase of cases) {
    // 准入检查类用例会真的写库，先快照、跑完再还原，避免测试污染真实数据
    let snapshot = null;
    if (testCase.snapshotReadiness) {
      snapshot = await fetch("http://127.0.0.1:18765/api/readiness?module=soutui&shop=local")
        .then((response) => response.json())
        .then((data) => data.checks || [])
        .catch(() => []);
    }
    await client.send("Page.navigate", {url: "about:blank"}, sessionId);
    await sleep(250);
    await client.send("Page.navigate", {url: `http://127.0.0.1:18765/#${testCase.route}`}, sessionId);
    await sleep(2400);
    client.events.length = 0;

    let outcome = {clicked: false};
    if (testCase.selector) {
      outcome = await evaluate(client, sessionId, `(() => {
        const nodes = [...document.querySelectorAll(${JSON.stringify(testCase.selector)})];
        if (!nodes.length) return {clicked: false, reason: "未找到目标元素"};
        nodes[0].click();
        return {clicked: true};
      })()`);
      await sleep(1400);
    }

    const state = await evaluate(client, sessionId, `(() => JSON.stringify({
      toasts: [...document.querySelectorAll("#toasts .toast")].map((node) => node.textContent),
      drawerOpen: !document.getElementById("drawer").hidden,
      modalOpen: !document.getElementById("modal").hidden,
      hash: location.hash,
      viewNodes: document.getElementById("view").querySelectorAll("*").length,
    }))()`);
    const parsed = JSON.parse(state || "{}");
    const problems = [];
    if (testCase.selector && !outcome.clicked && !testCase.optional) problems.push(outcome.reason || "点击失败");
    const badToast = (parsed.toasts || []).find((text) =>
      /Cannot read|undefined|NaN|is not a function|TypeError/.test(text));
    if (badToast) problems.push(`错误提示：${badToast}`);
    if (testCase.expect === "drawer" && !parsed.drawerOpen) problems.push("抽屉未打开");
    if (testCase.expect === "modal" && !parsed.modalOpen) problems.push("确认框未出现");
    if (testCase.expectToast && !(parsed.toasts || []).some((text) => text.includes(testCase.expectToast))) {
      problems.push(`未出现预期提示「${testCase.expectToast}」`);
    }
    if (testCase.expectHash && parsed.hash !== testCase.expectHash) {
      problems.push(`未跳转到 ${testCase.expectHash}（当前 ${parsed.hash}）`);
    }
    if (testCase.expectModule) {
      const activeModule = await evaluate(client, sessionId,
        `JSON.stringify({hash: location.hash, module: document.querySelector("#rd-module, select#readiness-module, [data-module-select]")?.value || null,
          title: document.getElementById("view-title")?.textContent || ""})`);
      const info = JSON.parse(activeModule || "{}");
      if (info.hash !== testCase.expectHash) problems.push(`跳转后 hash=${info.hash}`);
      const text = JSON.stringify(info);
      if (!/商机发现|opportunity/.test(text)) problems.push(`准入页没有定位到目标模块：${text.slice(0, 160)}`);
      parsed.hash = info.hash;
    }
    const exceptions = client.events.filter((event) => event.method === "Runtime.exceptionThrown");
    const consoleErrors = client.events.filter((event) =>
      event.method === "Runtime.consoleAPICalled" && event.params.type === "error");
    for (const exception of exceptions) {
      problems.push(`未捕获异常：${exception.params.exceptionDetails.exception?.description?.split("\n")[0]}`);
    }
    for (const entry of consoleErrors) {
      const text = entry.params.args.map((arg) => arg.value ?? arg.description ?? "").join(" ");
      problems.push(`控制台错误：${String(text).split("\n")[0].slice(0, 200)}`);
    }

    const label = `${testCase.route.padEnd(10)} ${testCase.name}`;
    if (problems.length) {
      failures.push({label, problems});
      console.log(`FAIL  ${label}`);
      for (const problem of problems.slice(0, 4)) console.log(`        - ${problem}`);
      console.log(`        · clicked=${outcome.clicked} drawer=${parsed.drawerOpen} modal=${parsed.modalOpen} toasts=${JSON.stringify(parsed.toasts || [])}`);
    } else {
      const toasts = (parsed.toasts || []).length ? ` · toast: ${parsed.toasts.join(" | ").slice(0, 60)}` : "";
      console.log(`ok    ${label}${toasts}`);
    }

    // 关掉可能残留的弹层，避免影响下一个用例
    await evaluate(client, sessionId, `(() => {
      document.querySelectorAll("[data-close-drawer],[data-close-modal]").forEach((node) => node.click());
      return true;
    })()`);

    if (snapshot && snapshot.length) {
      for (const row of snapshot) {
        await fetch("http://127.0.0.1:18765/api/readiness", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({
            module: "soutui", shop: "local", check_item: row.check_item,
            result: row.result || "未验证", evidence: row.evidence || "",
            fallback_behavior: row.fallback_behavior || "", blocker_reason: row.blocker_reason || "",
            owner: row.owner || "", planned_resolve_date: (row.planned_resolve_date || "").slice(0, 10),
          }),
        }).catch(() => {});
      }
    }
  }

  for (const testCase of stepCases) {
    await client.send("Page.navigate", {url: "about:blank"}, sessionId);
    await sleep(250);
    await client.send("Page.navigate", {url: `http://127.0.0.1:18765/#${testCase.route}`}, sessionId);
    await sleep(2400);
    client.events.length = 0;
    const problems = [];
    for (const selector of testCase.steps) {
      const outcome = await evaluate(client, sessionId, `(() => {
        const node = document.querySelector(${JSON.stringify(selector)});
        if (!node) return {clicked: false};
        node.click();
        return {clicked: true};
      })()`);
      if (!outcome?.clicked) problems.push(`未找到 ${selector}`);
      await sleep(1200);
    }
    const toasts = await evaluate(client, sessionId, `JSON.stringify([...document.querySelectorAll("#toasts .toast")].map((node) => node.textContent))`);
    const list = JSON.parse(toasts || "[]");
    if (testCase.expectToast && !list.some((text) => text.includes(testCase.expectToast))) {
      problems.push(`未出现预期提示「${testCase.expectToast}」`);
    }
    const badToast = list.find((text) => /Cannot read|undefined|NaN|is not a function|TypeError/.test(text));
    if (badToast) problems.push(`错误提示：${badToast}`);
    for (const entry of client.events.filter((event) => event.method === "Runtime.consoleAPICalled" && event.params.type === "error")) {
      const text = entry.params.args.map((arg) => arg.value ?? arg.description ?? "").join(" ");
      problems.push(`控制台错误：${String(text).split("\n")[0].slice(0, 200)}`);
    }
    const label = `${testCase.route.padEnd(10)} ${testCase.name}`;
    if (problems.length) {
      failures.push({label, problems});
      console.log(`FAIL  ${label}`);
      for (const problem of problems.slice(0, 4)) console.log(`        - ${problem}`);
      console.log(`        · toasts=${JSON.stringify(list)}`);
    } else {
      console.log(`ok    ${label} · toast: ${list.join(" | ").slice(0, 60)}`);
    }
    await evaluate(client, sessionId, `(() => {
      document.querySelectorAll("[data-close-drawer],[data-close-modal]").forEach((node) => node.click());
      return true;
    })()`);
  }

  await client.send("Target.closeTarget", {targetId});
  client.socket.close();
  chrome.kill();
  console.log(failures.length ? `\n${failures.length} 个用例失败` : "\n全部交互用例通过");
  if (failures.length) process.exitCode = 1;
}

main().catch((error) => {
  console.error("套件执行失败:", error.message);
  chrome.kill();
  process.exitCode = 1;
});
