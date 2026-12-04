"""只认「商品视频」标题下方的坑位：y >= 标题底边，且没有 has-src。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          const right = (box) => box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;")
end = text.index("          const empty = slots[0];", start)

new = '''          const right = (box) => box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;
          // 只认「商品视频」标题下方那一排：y 在标题底边以下 0~260px
          const below = (box) => !headBottom || (box.top >= headBottom - 6 && box.top <= headBottom + 260);
          const raw = [...document.querySelectorAll(
            "[class*='ImageItem_imageItem'], [class*='material-image-item']")]
            .filter(visible)
            .filter((node) => !/has-src/.test(String(node.className || "")))
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => right(row.box) && below(row.box))
            .sort((left, right2) => (left.box.left - right2.box.left)
              || (left.box.width - right2.box.width));
          const seen = new Set();
          const slots = [];
          for (const row of raw) {
            const key = `${Math.round(row.box.left)}x${Math.round(row.box.top)}`;
            if (seen.has(key)) continue;
            seen.add(key);
            slots.push({box: row.box, cls: String(row.node.className || "")});
          }
'''
text = text[:start] + new + text[end:]

# candidates 里补上「在哪一排」的信息
text = text.replace("""            head_bottom: Math.round(headBottom)}));""",
                    """            head_bottom: Math.round(headBottom),
            below_head: Math.round(row.box.top) >= Math.round(headBottom) - 6}));""", 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
