"use strict";

const assert = require("node:assert/strict");
const {test, afterEach} = require("node:test");
const {finishMainVideoFileUpload, readMainVideoSlot, selectUploadedMainVideo} =
  require("../product-page-extension/main-video.js");

afterEach(() => {
  delete global.document;
  delete global.location;
});

function element(text, attributes = {}) {
  return {
    innerText: text,
    getClientRects: () => [{}],
    getBoundingClientRect: () => ({width: 124, height: 124}),
    getAttribute: key => attributes[key] || null,
    querySelectorAll: () => [],
    closest: () => null,
    click() { this.clicks = (this.clicks || 0) + 1; },
  };
}

test("reads the count badge, the unnumbered first clip, and an empty video slot", () => {
  const pid = "1096514734143";
  const header = element("卖点介绍 视频");
  const row = element(`ID ${pid}`);
  const cell = element("");
  const thumbnail = {...element("", {src: "/cover.jpg"}), tagName: "IMG"};
  header.querySelectorAll = () => [element("卖点介绍"), element("视频")];
  row.querySelectorAll = () => [element(""), cell];
  global.document = {querySelectorAll: () => [header, row]};
  assert.equal(readMainVideoSlot(pid).count, 0);
  cell.querySelectorAll = () => [thumbnail];
  assert.equal(readMainVideoSlot(pid).count, 1);
  cell.innerText = "4";
  assert.equal(readMainVideoSlot(pid).count, 4);
  cell.innerText = "5";
  assert.equal(readMainVideoSlot(pid).count, 5);
  assert.equal(readMainVideoSlot("1096514734144").count, null);
});

test("clicks 完成 only after the uploader reports a completed file", () => {
  const button = element("完成");
  const panel = element("正在上传");
  button.parentElement = panel;
  global.document = {body: element(""), querySelectorAll: () => [button]};
  assert.equal(finishMainVideoFileUpload().clicked, false);
  panel.innerText = "1 个文件已上传";
  const cover = element("", {src: "//example.test/upload-cover.jpg"});
  panel.querySelectorAll = () => [cover];
  assert.deepEqual(finishMainVideoFileUpload(), {
    uploaded: true, clicked: true, covers: ["//example.test/upload-cover.jpg"],
  });
  assert.equal(button.clicks, 1);
});

function picker(rows, hidden = false) {
  global.location = {href: "https://example.test/video-selector"};
  const confirmButton = element("确认上传(0)");
  const hideUnavailable = element("隐藏不可用");
  const hideControl = {...element(""), checked: hidden};
  hideUnavailable.querySelector = () => hideControl;
  hideControl.click = () => { hideControl.checked = false; };
  const cards = rows.map(([title, src, status = ""]) => {
    const checkbox = element("");
    checkbox.click = () => { checkbox.checked = true; confirmButton.innerText = "确认上传(1)"; };
    const titleNode = element(title, {title});
    const image = element("", {src});
    const card = element(`${title} ${status}`);
    card.querySelectorAll = () => [titleNode];
    card.querySelector = selector => selector === "img" ? image
      : selector.includes("checkbox") ? checkbox : titleNode;
    return {card, checkbox};
  });
  global.document = {
    body: element(""), querySelectorAll: selector => {
      if (selector === "label") return [hideUnavailable];
      if (selector.includes("button")) return [confirmButton];
      return cards.map(({card}) => card);
    },
  };
  return cards.map(({checkbox}) => checkbox);
}

test("matches a new cover without picking an old video with the same shortened title", () => {
  const filename = "B1476F58242FlowAI12月10日_2.mp4";
  const title = "B1476F58242FlowAI12月";
  const [oldVideo, newVideo] = picker([[title, "//example.test/old.jpg"], [title, "//example.test/new.jpg"]]);
  const evidence = {pick: true, previousCovers: ["old.jpg"]};
  assert.equal(selectUploadedMainVideo(filename, evidence).selected, false);
  assert.equal(oldVideo.checked, undefined);
  assert.equal(newVideo.checked, true);
  assert.equal(selectUploadedMainVideo(filename, evidence).selected, true);
});

test("a fresh upload ignores a previously visible exact filename", () => {
  const filename = "B0623H5D832FlowAI12月10日.mp4";
  const [oldVideo] = picker([[filename, "/old.jpg"]]);
  const state = selectUploadedMainVideo(filename, {
    pick: true, freshUpload: true, previousCovers: ["old.jpg"],
  });
  assert.equal(state.has_target, false);
  assert.equal(oldVideo.checked, undefined);
});

test("resumes a legacy upload by its logged title only when it is unique", () => {
  const filename = "B1476F58242FlowAI12月10日_2.mp4";
  const title = "B1476F58242FlowAI12月";
  let controls = picker([[title, "/one.jpg"], [title, "/two.jpg"]]);
  assert.equal(selectUploadedMainVideo(filename, {pick: true, uploadTitle: title}).collisions, 2);
  assert.equal(controls.some(control => control.checked), false);
  controls = picker([[title, "/one.jpg"]]);
  selectUploadedMainVideo(filename, {pick: true, uploadTitle: title});
  assert.equal(controls[0].checked, true);
});

test("waits for the matching review card and only picks it when selectable", () => {
  const filename = "B0623H5D832FlowAI12月10日.mp4";
  const title = "B0623H5D832FlowAI12月";
  let controls = picker([
    [title, "/other.jpg"], [title, "/target.jpg", "审核中"],
  ], true);
  const evidence = {pick: true, cardKey: "target.jpg", uploadTitle: title};
  assert.equal(selectUploadedMainVideo(filename, evidence).loading, true);
  const reviewing = selectUploadedMainVideo(filename, evidence);
  assert.equal(reviewing.reviewing, true);
  assert.equal(reviewing.selected, false);
  assert.equal(controls.some(control => control.checked), false);

  controls = picker([[title, "/other.jpg"]]);
  assert.equal(selectUploadedMainVideo(filename, evidence).has_target, false);
  assert.equal(controls[0].checked, undefined);

  controls = picker([[title, "/other.jpg", "审核中"], [title, "/target.jpg"]]);
  assert.equal(selectUploadedMainVideo(filename, evidence).reviewing, false);
  assert.equal(selectUploadedMainVideo(filename, evidence).selected, true);
  assert.equal(controls[0].checked, undefined);
  assert.equal(controls[1].checked, true);
});

test("recognizes a newly visible exact upload and protects a rejected target", () => {
  const filename = "B0623H5D832FlowAI12月10日.mp4";
  const [control] = picker([[filename, "/rejected.jpg", "审核未通过"]]);
  const state = selectUploadedMainVideo(filename, {pick: true, previousCovers: []});
  assert.equal(state.newly_visible_exact, true);
  assert.equal(state.rejected, true);
  assert.equal(state.selected, false);
  assert.equal(control.checked, undefined);
});
