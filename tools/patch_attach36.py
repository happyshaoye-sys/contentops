"""把弹层每拍里的「顺手点一下卡片」删掉，只留观测。

3.66 里每拍都会自己合成点击卡片并把 clicked_card 置真，于是编排层以为点过了
（cardClickedOnce=true），3.67 的分步试选片一次都没跑起来。观测归观测、点选归点选。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          if (hasTarget && !alreadyClicked) {")
end = text.index(
    "          const button = [...document.querySelectorAll(\"button, div, span, [class*='btn']\")]",
    start)
old = text[start:end]

new = """          if (hasTarget) {
            // 只观测（判断是不是审核中），点击交给编排层的「分步试选片」，
            // 否则一拍里的合成点击会先把 cardClickedOnce 置真，分步试选片就再也不会跑。
            const target = cards
              .filter((node) => textOf(node).includes(stem))
              .filter((node) => node.querySelector("img"))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0];
            if (target) {
              reviewing = /审核中|转码中|处理中/.test(textOf(target));
              cardCls = String(target.className || "").slice(0, 40);
            }
          }
"""

PATH.write_text(text[:start] + new + text[end:], encoding="utf-8")
print("beat click block:", len(old), "->", len(new))
