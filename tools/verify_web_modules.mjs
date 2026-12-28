// 前端模块整体加载自检：把 web/js 下每个模块都 import 一遍。
//
// 为什么要它：浏览器里只要有一个模块语法错，整张 import 图就挂了 ——
// app.js 的 boot() 根本不执行，左侧永远停在 index.html 里的占位「调度引擎连接中…」，
// 而且 node --check 对 ESM 文件不报错（2026-12-19 删卡片时少删了一个右花括号，就是这么卡住的）。
//
// 用法：node tools/verify_web_modules.mjs
// 退出码：全部通过 0，有失败 1。

import { readdirSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";

const root = path.resolve("web/js");

function makeNode(id = "") {
  return {
    id, innerHTML: "", textContent: "", value: "", hidden: false, disabled: false,
    dataset: {}, style: {}, children: [],
    classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
    addEventListener() {}, removeEventListener() {}, appendChild() {}, remove() {},
    // 2026-12-28：app.js 改成每次渲染 clone 一个新 #view（避免旧请求盖掉新页面）
    cloneNode() { return makeNode(id); }, replaceWith() {}, isConnected: true,
    querySelector: () => makeNode("q"), querySelectorAll: () => [],
    closest: () => null, focus() {}, scrollIntoView() {}, insertAdjacentHTML() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: 20 }),
  };
}

const nodes = new Map();
globalThis.document = {
  hidden: false,
  getElementById: (id) => nodes.get(id) || makeNode(id),
  querySelector: () => makeNode("q"),
  querySelectorAll: () => [],
  createElement: () => makeNode("new"),
  addEventListener() {},
  body: makeNode("body"),
  documentElement: makeNode("html"),
};
globalThis.window = {
  addEventListener() {}, scrollTo() {},
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  location: { hash: "", href: "http://127.0.0.1:18765/", pathname: "/", search: "" },
};
globalThis.location = globalThis.window.location;
globalThis.history = { replaceState() {}, pushState() {} };
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.fetch = async () => ({
  ok: true, status: 200, url: "http://127.0.0.1:18765/api/health",
  text: async () => "{}", json: async () => ({}),
});
globalThis.setInterval = () => 0;
globalThis.clearInterval = () => {};
globalThis.addEventListener = () => {};

function collect(folder) {
  const out = [];
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const full = path.join(folder, entry.name);
    if (entry.isDirectory()) out.push(...collect(full));
    else if (entry.name.endsWith(".js")) out.push(full);
  }
  return out;
}

const files = collect(root).sort();
let failed = 0;
for (const file of files) {
  const rel = path.relative(path.resolve("."), file);
  try {
    await import(pathToFileURL(file).href);
    console.log("ok  ", rel);
  } catch (error) {
    failed += 1;
    console.log("FAIL", rel, "→", error.name, error.message);
  }
}
console.log(`\n模块 ${files.length} 个，失败 ${failed} 个`);
process.exit(failed ? 1 : 0);
