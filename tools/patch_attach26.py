"""补丁：卡片已在列表且未审核中时，用 CDP 真鼠标点缩略图（合成事件不生效时这是最后一张牌）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

anchor = "      if (ready.has_target && waited % 10 === 5) {"
addition = """      if (ready.has_target && !ready.reviewing && ready.count === 0 && waited % 4 === 0) {
        const mouse = await pickByTrustedMouse();
        cardPick = {...(cardPick || {}), mouse};
        if (mouse && mouse.ok) {
          await new Promise((resolve) => setTimeout(resolve, 1200));
        }
      }
      if (ready.has_target && waited % 10 === 5) {"""
if anchor in text and "pickByTrustedMouse();" not in text:
    text = text.replace(anchor, addition, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| trusted in loop:", "const mouse = await pickByTrustedMouse();" in text)
