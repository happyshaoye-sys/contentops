"""空坑位判据：类名 `placeholder-src`（空）/ `has-src`（已有视频），点空坑位里的 placeholder-container。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          const anchorY = slots.length ? (slots[0].box.top + slots[0].box.height / 2) : 0;")
end = text.index("          const holder = empties[0];", start)
old = text[start:end]

new = '''          // 坑位容器：material-image-item / ImageItem_imageItem；空的带 placeholder-src，已有视频的带 has-src
          const slots = [...document.querySelectorAll(
            "[class*='ImageItem_imageItem'], [class*='material-image-item']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;
            })
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .sort((left, right) => left.box.left - right.box.left);
          const candidates = slots.map((row) => ({
            cls: String(row.node.className || "").slice(0, 56),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            x: Math.round(row.box.left + row.box.width / 2),
            empty: /placeholder-src/.test(String(row.node.className || ""))
              && !/has-src/.test(String(row.node.className || ""))}));
          const empties = slots.filter((row) => /placeholder-src/.test(String(row.node.className || ""))
            && !/has-src/.test(String(row.node.className || "")));
          if (!empties.length) {
            return {clicked: false, why: "右侧没找到空视频坑位", candidates};
          }
'''
text = text[:start] + new + text[end:]

# 点空坑位里的占位容器 / 图标
old_target = """          const target = [...holder.node.querySelectorAll(
            "i, svg, [class*='add'], [class*='Add'], [class*='plus'], [class*='upload'], [class*='empty'], button")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.width >= 8 && box.height >= 8;
            })[0] || holder.node;"""
new_target = """          const target = [...holder.node.querySelectorAll(
            "[class*='placeholder-container'], [class*='materialImageUpload'], [class*='add'],"
            + " [class*='plus'], [class*='upload'], i, svg, button")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.width >= 8 && box.height >= 8;
            })[0] || holder.node;"""
assert old_target in text, "target 锚点没找到"
text = text.replace(old_target, new_target, 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
