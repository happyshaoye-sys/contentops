"""补丁：搜索框填写要在轮询之前无条件做一次（原来塞在「卡片已出现」分支里，形成死锁）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

anchor = "      if (waited === 3) {"
addition = """      if (waited === 2) {
        // 先无条件搜一次商品 ID：不搜的话列表里根本没有目标视频，has_target 永远 false
        await chrome.scripting.executeScript({
          target: {tabId, allFrames: true},
          args: [productId],
          func: (pid) => {
            const input = [...document.querySelectorAll("input")]
              .find((node) => /搜索视频|名称|视频ID/i.test(node.getAttribute("placeholder") || ""));
            if (!input) return {searched: false};
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
            setter.call(input, pid);
            input.dispatchEvent(new Event("input", {bubbles: true}));
            input.dispatchEvent(new Event("change", {bubbles: true}));
            input.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", code: "Enter",
              keyCode: 13, which: 13, bubbles: true}));
            return {searched: true};
          },
        }).catch(() => []);
        progress("搜索商品ID", true, `在弹层搜索框填入 ${productId}`);
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
      if (waited === 3) {"""
if anchor in text and "在弹层搜索框填入" not in text:
    text = text.replace(anchor, addition, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| search first:", "在弹层搜索框填入" in text)
