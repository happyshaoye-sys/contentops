"""补丁：卡片处于「审核中」时不点（点了也没用，会点到提示层），等它变成可选再点。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """          let clickedCard = false;
          let cardCls = "";
          if (hasTarget) {"""
new = """          let clickedCard = false;
          let cardCls = "";
          let reviewing = false;
          if (hasTarget) {"""
if old in text:
    text = text.replace(old, new, 1)

old2 = """            if (target) {
              // 命中的常是「文件名标题」那一层（VideoList--card-title），
              // 真正可点的是缩略图 <img>，所以取它的中心坐标。
              const thumb = target.querySelector("img") || target;"""
new2 = """            if (target) reviewing = /审核中|转码中|处理中/.test(textOf(target));
            // 审核/转码中的卡片点不动，等它变成可选
            if (target && !reviewing) {
              // 命中的常是「文件名标题」那一层（VideoList--card-title），
              // 真正可点的是缩略图 <img>，所以取它的中心坐标。
              const thumb = target.querySelector("img") || target;"""
if old2 in text:
    text = text.replace(old2, new2, 1)

text = text.replace("return {found: false, has_target: hasTarget, clicked_card: clickedCard, card_cls: cardCls,",
                    "return {found: false, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls,")
text = text.replace("return {found: true, count, disabled, has_target: hasTarget, clicked_card: clickedCard, card_cls: cardCls, dialog: true,",
                    "return {found: true, count, disabled, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls, dialog: true,")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| reviewing:", text.count("reviewing"))
