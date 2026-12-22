// Shift+点击区间多选（ui.shiftRange，2026-12-22）：和视频仓库那套一个行为，
// 生图中心 / 图文飞轮 / 视频飞轮 / 内容任务 / 素材中心 / 视频仓库本地导入都改用它。
// 用一个最小 DOM 桩把行为钉住，跑法：node --test tests/test_shift_range.mjs
import assert from "node:assert/strict";
import test from "node:test";

import { shiftRange } from "../web/js/ui.js";

function makeBox(id, { disabled = false, checked = false, group = null } = {}) {
  const attrs = group === null ? {} : { "data-key": group };
  const box = {
    id, checked, disabled, fired: 0,
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    closest: (selector) => (box._match(selector) ? box : null),
    _match: () => true,
    dispatchEvent: (event) => { if (event?.type === "change") box.fired += 1; return true; },
  };
  return box;
}

function makeRoot(boxes) {
  const listeners = {};
  return {
    boxes,
    addEventListener: (type, handler) => { listeners[type] = listeners[type] || []; listeners[type].push(handler); },
    querySelectorAll: () => boxes,
    contains: () => true,
    fire(type, event) { (listeners[type] || []).forEach((handler) => handler(event)); },
  };
}

const click = (root, box, { shift = false } = {}) => {
  box.checked = !box.checked;          // 浏览器里 click 触发时 checked 已经是新值
  root.fire("click", { target: box, shiftKey: shift });
};

test("先点一个、再按 Shift 点另一个：中间全部跟着后点那个的状态走", () => {
  const boxes = [1, 2, 3, 4, 5].map((n) => makeBox(n));
  const root = makeRoot(boxes);
  shiftRange(root, "input[data-pick]");
  click(root, boxes[0]);
  click(root, boxes[3], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, true, true, true, false]);
  assert.equal(boxes[1].fired, 1, "被区间带上的框要补发 change（页面上的计数靠它）");
  assert.equal(boxes[0].fired, 0, "被点的那个框自己不发 change");

  // 再 Shift 点第 2 个框（取消勾选）→ 锚点在第 4 个，区间 2~4 全取消，第 1 个不动
  // （和视频仓库那套一致：每次点击都会把锚点挪到刚点的那个框）
  click(root, boxes[1], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, false, false, false, false]);
});

test("不按 Shift 时只动自己，并且把锚点挪到新点的那个", () => {
  const boxes = [1, 2, 3, 4].map((n) => makeBox(n));
  const root = makeRoot(boxes);
  shiftRange(root, "input[data-pick]");
  click(root, boxes[0]);
  click(root, boxes[2]);                     // 普通点击 → 锚点变成第 3 个
  assert.deepEqual(boxes.map((box) => box.checked), [true, false, true, false]);
  click(root, boxes[3], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, false, true, true]);
});

test("按 data-key 分组：同一篇的图一组，不会连到别的篇", () => {
  const boxes = [
    makeBox("a1", { group: "p1:1" }), makeBox("a2", { group: "p1:1" }), makeBox("a3", { group: "p1:1" }),
    makeBox("b1", { group: "p2:1" }), makeBox("b2", { group: "p2:1" }),
  ];
  const root = makeRoot(boxes);
  shiftRange(root, "input[data-bs-img]", { group: "data-key" });
  click(root, boxes[0]);
  click(root, boxes[2], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, true, true, false, false]);
  // 另一组里自己点自己选，区间不影响第一组
  click(root, boxes[3]);
  click(root, boxes[4], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, true, true, true, true]);
  click(root, boxes[3], { shift: true });   // 取消 b1..b2
  assert.deepEqual(boxes.map((box) => box.checked), [true, true, true, false, false]);
});

test("disabled 的框跳过（比如已发布的篇）", () => {
  const boxes = [makeBox(1), makeBox(2, { disabled: true }), makeBox(3), makeBox(4)];
  const root = makeRoot(boxes);
  shiftRange(root, "input[data-bs-pick]");
  click(root, boxes[0]);
  click(root, boxes[3], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, false, true, true]);
  assert.equal(boxes[1].fired, 0);
});

test("同一个 root + 选择器只绑一次（重复调用不会一次点两头都跳）", () => {
  const boxes = [1, 2, 3].map((n) => makeBox(n));
  const root = makeRoot(boxes);
  shiftRange(root, "input[data-pick]");
  shiftRange(root, "input[data-pick]");
  shiftRange(root, "input[data-pick]");
  click(root, boxes[0]);
  click(root, boxes[2], { shift: true });
  assert.deepEqual(boxes.map((box) => box.checked), [true, true, true]);
  assert.equal(boxes[1].fired, 1, "只该有一条 listener 在跑");
});
