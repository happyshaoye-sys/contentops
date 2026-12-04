"""空坑位 hover 加强：先移到窗口空白 → 分两小步移入坑位 → 补 pointerType → 多等一会儿。

单次 mouseMoved 直接跳过去时，千牛的下拉有时不触发（同一个注入在图片坑位却能出「图片编辑」）。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """          const mouse = async (type, x, y, press) => {
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent",
              press ? {type, x, y, button: "left", clickCount: 1, buttons: 1}
                : {type, x, y, buttons: 0}).catch(() => {});
          };
          await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
          await mouse("mouseMoved", slotHover.x, slotHover.y);
          await new Promise((resolve) => setTimeout(resolve, 900));"""
new = """          const mouse = async (type, x, y, press) => {
            const payloadArg = press
              ? {type, x, y, button: "left", clickCount: 1, buttons: 1, pointerType: "mouse"}
              : {type, x, y, buttons: 0, pointerType: "mouse"};
            await chrome.debugger.sendCommand({tabId}, "Input.dispatchMouseEvent", payloadArg)
              .catch(() => {});
          };
          await chrome.debugger.sendCommand({tabId}, "Page.bringToFront").catch(() => {});
          await new Promise((resolve) => setTimeout(resolve, 350));
          // ① 先挪到窗口空白处，让「上一次」的 hover 状态清掉
          await mouse("mouseMoved", 40, 40);
          await new Promise((resolve) => setTimeout(resolve, 220));
          // ② 分两小步移进坑位（一步跳过去有时不触发下拉）
          await mouse("mouseMoved", slotHover.x - 14, slotHover.y - 14);
          await new Promise((resolve) => setTimeout(resolve, 160));
          await mouse("mouseMoved", slotHover.x, slotHover.y);
          await new Promise((resolve) => setTimeout(resolve, 260));
          await mouse("mouseMoved", slotHover.x + 2, slotHover.y + 2);
          await new Promise((resolve) => setTimeout(resolve, 900));"""
assert old in text, "hover 锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
