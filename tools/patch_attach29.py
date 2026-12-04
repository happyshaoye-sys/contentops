"""最后一招：直接调用 React 挂在节点上的 onClick（__reactProps$ 里），不再依赖真实手势。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """              if (typeof at.click === "function") at.click();
              if (at !== thumb && typeof thumb.click === "function") thumb.click();
              if (at !== target && typeof target.click === "function") target.click();"""
new = """              if (typeof at.click === "function") at.click();
              if (at !== thumb && typeof thumb.click === "function") thumb.click();
              if (at !== target && typeof target.click === "function") target.click();
              // React 把 props 挂在 DOM 节点上（__reactProps$xxx），直接调用它的 onClick，
              // 不依赖浏览器是否认为这是一次「真实手势」。从卡片往上找 6 层。
              let reactCalled = false;
              let cursor = thumb;
              for (let depth = 0; depth < 6 && cursor && !reactCalled; depth += 1) {
                const key = Object.keys(cursor).find((name) => name.startsWith("__reactProps$"));
                if (key) {
                  const props = cursor[key] || {};
                  const handler = props.onClick || props.onMouseDown || props.onSelect;
                  if (typeof handler === "function") {
                    try {
                      handler({nativeEvent: {}, target: cursor, currentTarget: cursor,
                        preventDefault() {}, stopPropagation() {},
                        button: 0, clientX: px, clientY: py});
                      reactCalled = true;
                    } catch (err) { /* 处理函数自己抛错就跳过 */ }
                  }
                }
                cursor = cursor.parentElement;
              }
              clickedCard = true;
              cardCls = String(at.className || at.tagName || "").slice(0, 30) + (reactCalled ? "|react" : "");"""
if old in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| react props:", "__reactProps$" in text)
