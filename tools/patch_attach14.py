"""补丁：轮询里判定「目标卡片是否已出现」用全量卡片扫描（has_target），而不是只看前 4 条样本。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 轮询注入函数加参数 wantStem，并返回 has_target
old = """      const framesResult = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        func: () => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const button = [...document.querySelectorAll("button, div, span, [class*='btn']")]
            .filter(visible)
            .filter((node) => /确认上传\\s*[（(]?\\s*\\d+/.test(textOf(node)))"""
new = """      const framesResult = await chrome.scripting.executeScript({
        target: {tabId, allFrames: true},
        args: [wantStem],
        func: (stem) => {
          const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const cards = [...document.querySelectorAll(
            "[class*='card'], [class*='Card'], [class*='item'], [class*='Item']")]
            .filter(visible).filter((node) => node.getBoundingClientRect().width >= 120);
          const hasTarget = stem ? cards.some((node) => textOf(node).includes(stem)) : false;
          const button = [...document.querySelectorAll("button, div, span, [class*='btn']")]
            .filter(visible)
            .filter((node) => /确认上传\\s*[（(]?\\s*\\d+/.test(textOf(node)))"""
if old in text:
    text = text.replace(old, new, 1)

# 2) 返回值里加上 has_target
old2 = """          if (!button) return {found: false, dialog: /视频选择|全部/.test(document.body.innerText || "")};"""
new2 = """          if (!button) {
            return {found: false, has_target: hasTarget,
              dialog: /视频选择|全部/.test(document.body.innerText || "")};
          }"""
if old2 in text:
    text = text.replace(old2, new2, 1)

old3 = """          return {found: true, count, disabled, dialog: true,"""
new3 = """          return {found: true, count, disabled, has_target: hasTarget, dialog: true,"""
if old3 in text:
    text = text.replace(old3, new3, 1)

# 3) listReady 改用 has_target
old4 = """      const listReady = (ready && Array.isArray(ready.grid) ? ready.grid : [])
        .some((line) => String(line).includes(wantStem));"""
new4 = """      const listReady = Boolean(ready && ready.has_target);"""
if old4 in text:
    text = text.replace(old4, new4, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text,
      "| has_target:", text.count("has_target"), "| listReady:", "listReady = Boolean" in text)
