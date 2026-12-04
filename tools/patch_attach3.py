"""补丁：选片前在弹层搜索框里输入成片名主干，让列表只剩目标视频。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """        // 先点左侧「全部」分组：弹层刚打开时列表可能是空的，点一下才拉数据
        await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          func: () => {
            const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
            const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
            const group = [...document.querySelectorAll("[class*='VideoGroupList--menu-item'], li")]
              .filter(visible).filter((node) => textOf(node) === "全部")[0];
            if (!group) return {clicked: false, cards: document.querySelectorAll("[class*='videoItem']").length};
            group.click();
            return {clicked: true, cards: document.querySelectorAll("[class*='videoItem']").length,
              at: location.href.slice(0, 40)};
          },
        }).catch(() => []);"""
new = """        // 在弹层搜索框里输入成片名主干，让列表只剩目标视频（列表默认只显示一部分，按名字硬找找不到）
        await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          args: [wantStem],
          func: (stem) => {
            const input = [...document.querySelectorAll("input")]
              .find((node) => /搜索视频|名称|视频ID/i.test(node.getAttribute("placeholder") || ""));
            if (!input) {
              return {searched: false, cards: document.querySelectorAll("[class*='videoItem']").length,
                at: location.href.slice(0, 40)};
            }
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
            setter.call(input, stem);
            input.dispatchEvent(new Event("input", {bubbles: true}));
            input.dispatchEvent(new Event("change", {bubbles: true}));
            input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
              keyCode: 13, which: 13, bubbles: true}));
            return {searched: true, cards: document.querySelectorAll("[class*='videoItem']").length,
              at: location.href.slice(0, 40)};
          },
        }).catch(() => []);"""
if old in text:
    text = text.replace(old, new)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text)
