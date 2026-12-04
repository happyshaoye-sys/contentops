"""关键补丁：把「点卡片」放进轮询同一次注入里（同一个 DOM 瞬间），消除轮询能看到卡片、
选片注入却看不到卡片的时序差。点完立刻返回 clicked_card，下一拍就能看到 确认上传(N)。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """          const hasTarget = stem ? cards.some((node) => textOf(node).includes(stem)) : false;"""
new = """          const hasTarget = stem ? cards.some((node) => textOf(node).includes(stem)) : false;
          // 和判定同一瞬间就把卡片点掉：先按文字挑最小的一层卡片，点它中心偏上（缩略图）
          let clickedCard = false;
          let cardCls = "";
          if (hasTarget) {
            const target = cards
              .filter((node) => textOf(node).includes(stem))
              .sort((left, right) => {
                const a = left.getBoundingClientRect();
                const b = right.getBoundingClientRect();
                return a.width * a.height - b.width * b.height;
              })[0];
            if (target) {
              const box = target.getBoundingClientRect();
              const px = box.left + box.width / 2;
              const py = box.top + Math.min(box.height * 0.4, box.height - 10);
              const at = document.elementFromPoint(px, py) || target;
              const base = {bubbles: true, cancelable: true, composed: true,
                clientX: px, clientY: py, view: window};
              for (const type of ["pointerover", "mouseover", "pointerdown", "mousedown",
                "pointerup", "mouseup", "click"]) {
                const EventType = type.startsWith("pointer") ? PointerEvent : MouseEvent;
                at.dispatchEvent(new EventType(type, base));
              }
              if (typeof at.click === "function") at.click();
              if (at !== target && typeof target.click === "function") target.click();
              clickedCard = true;
              cardCls = String(at.className || at.tagName || "").slice(0, 40);
            }
          }"""
if old in text:
    text = text.replace(old, new, 1)

text = text.replace("          if (!button) {\n            return {found: false, has_target: hasTarget,",
                    "          if (!button) {\n            return {found: false, has_target: hasTarget, clicked_card: clickedCard, card_cls: cardCls,")
text = text.replace("          return {found: true, count, disabled, has_target: hasTarget, dialog: true,",
                    "          return {found: true, count, disabled, has_target: hasTarget, clicked_card: clickedCard, card_cls: cardCls, dialog: true,")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| clickedCard:", text.count("clickedCard"))
