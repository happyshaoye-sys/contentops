"""根因候选：轮询里每一拍都在点卡片，等于反复「选中→取消」；而且点完在同一拍读计数拿的是旧值。

改成：只点一次（clickedOnce 传进注入函数），之后只观察不回点。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 注入函数多收一个 alreadyClicked 参数，已点过就不再点
text = text.replace("        args: [wantStem],\n        func: (stem) => {",
                    "        args: [wantStem, cardClickedOnce],\n        func: (stem, alreadyClicked) => {", 1)
text = text.replace("          if (hasTarget) {\n            const target = cards",
                    "          if (hasTarget && !alreadyClicked) {\n            const target = cards", 1)

# 2) 外层加状态位，并在拿到结果后置位
text = text.replace("    let cardPick = null;\n    let pickTries = 0;",
                    "    let cardPick = null;\n    let pickTries = 0;\n    let cardClickedOnce = false;", 1)
text = text.replace("      ready = rows.find((row) => row.found) || rows.find((row) => row.dialog)\n        || {found: false};",
                    "      ready = rows.find((row) => row.found) || rows.find((row) => row.dialog)\n        || {found: false};\n"
                    "      if (ready.clicked_card) cardClickedOnce = true;", 1)

# 3) 真鼠标那条也只在没点过时跑
text = text.replace("      if (ready.has_target && !ready.reviewing && ready.count === 0 && waited % 4 === 0) {",
                    "      if (ready.has_target && !ready.reviewing && ready.count === 0 && !cardClickedOnce) {", 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text,
      "| once:", text.count("cardClickedOnce"), "| guard:", "&& !alreadyClicked" in text)
