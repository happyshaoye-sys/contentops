"""补丁：每轮把目标卡片的 HTML 片段写进回执（人工点选前后对比用）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """          let clickedCard = false;
          let cardCls = "";
          let reviewing = false;"""
new = """          let clickedCard = false;
          let cardCls = "";
          let reviewing = false;
          let cardSnap = "";
          if (hasTarget) {
            const sample = cards.filter((node) => textOf(node).includes(stem))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return b.width * b.height - a.width * a.height;
              })[0];
            if (sample) {
              cardSnap = String(sample.outerHTML || "")
                .replace(/\\s+/g, " ")
                .replace(/(class|style)="[^"]{60,}"/g, "$1=\\"…\\"")
                .slice(0, 500);
            }
          }"""
if old in text:
    text = text.replace(old, new, 1)

text = text.replace('return {found: false, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls,',
                    'return {found: false, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls, card_snap: cardSnap,')
text = text.replace('return {found: true, count, disabled, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls, dialog: true,',
                    'return {found: true, count, disabled, has_target: hasTarget, reviewing, clicked_card: clickedCard, card_cls: cardCls, card_snap: cardSnap, dialog: true,')

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| snap:", text.count("card_snap"))
