"""补丁：真鼠标点完立刻截图（attach-after-click），用眼睛确认卡片到底有没有被勾上。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """        if (mouse && mouse.ok) {
          await new Promise((resolve) => setTimeout(resolve, 1200));
        }"""
new = """        if (mouse && mouse.ok && !cardPick?.shot) {
          await new Promise((resolve) => setTimeout(resolve, 1500));
          try {
            await chrome.debugger.attach({tabId}, "1.3");
            const saved = await snapShot(config, {tabId}, "attach-after-click");
            cardPick = {...cardPick, shot: saved};
            await chrome.debugger.detach({tabId});
          } catch (error) {
            cardPick = {...cardPick, shot: String(error.message || error).slice(0, 80)};
          }
        }"""
if old in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| shot after click:", "attach-after-click" in text)
