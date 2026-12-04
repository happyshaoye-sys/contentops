"""补丁：选片交替两种点法——奇数轮只做 CDP 真鼠标点封面，偶数轮只做 DOM 点勾选框，
避免「DOM 点一次 + 鼠标再点一次」互相抵消（两下等于没选）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) DOM 选片那一段：加 onlyPoint 参数，奇数轮只返回坐标不点
text = text.replace(
    """        const picked = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true}, args: [wantStem],
          func: (label) => {""",
    """        const useMouse = pickTries % 2 === 1;
        const picked = await chrome.scripting.executeScript({
          target: {tabId, allFrames: true}, args: [wantStem, useMouse],
          func: (label, onlyPoint) => {""")

text = text.replace(
    """            const input = node.querySelector('input[type="checkbox"]');""",
    """            if (onlyPoint) {
              const cover = node.querySelector("[class*='itemCover']") || node;
              const coverRect = cover.getBoundingClientRect();
              return {clicked: true, only_point: true, text: textOf(node).slice(0, 40),
                x: Math.round(coverRect.left + coverRect.width / 2),
                y: Math.round(coverRect.top + coverRect.height / 2)};
            }
            const input = node.querySelector('input[type="checkbox"]');""")

# 2) 任何一轮都要考虑用真鼠标：奇数轮或无勾选框时
text = text.replace(
    """        if (cardPick.after === false) {
          cardPick = {...cardPick, mouse: await pickByTrustedMouse()};
        }""",
    """        if (cardPick.after === false || cardPick.only_point) {
          cardPick = {...cardPick, mouse: await pickByTrustedMouse()};
        }""")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text,
      "| onlyPoint:", "only_point" in text,
      "| useMouse:", "useMouse = pickTries" in text)
