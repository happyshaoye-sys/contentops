"""空坑位改成「按距离『商品视频』标题最近的 placeholder 坑位」定位。

按类名挑会被主图/白底图/透明图几排干扰（下拉出来是「图片编辑」）。这里改成：
先找所有空坑位的 placeholder 容器，再取「距商品视频标题下方最近」的那个。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          const headBottom = head ? head.getBoundingClientRect().bottom : 0;")
end = text.index("          const candidates = slots.map((row) => ({cls: row.cls.slice(0, 56),", start)

new = '''          const headBottom = head ? head.getBoundingClientRect().bottom : 0;
          const right = (box) => box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;
          // 空坑位：placeholder-src 的 imageItem，或里面的 placeholder-container
          const raw = [...document.querySelectorAll(
            "[class*='placeholder-src'], [class*='material-image-item-placeholder-container']")]
            .filter(visible)
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => right(row.box))
            .sort((left, right2) => (Math.abs(left.box.top - (headBottom + 40)))
              - (Math.abs(right2.box.top - (headBottom + 40))));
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

old_pick = """          const empty = slots.find((row) => /placeholder-src/.test(row.cls) && !/has-src/.test(row.cls));
          if (!empty) return {ok: false, why: "右侧没找到空视频坑位", candidates};"""
new_pick = """          const empty = slots[0];
          if (!empty) return {ok: false, why: "右侧没找到空视频坑位", candidates};"""
assert old_pick in text, "empty 锚点没找到"
text = text.replace(old_pick, new_pick, 1)

# candidates 的 empty 字段改成「是不是 placeholder」
text = text.replace("""          const candidates = slots.map((row) => ({cls: row.cls.slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            empty: /placeholder-src/.test(row.cls) && !/has-src/.test(row.cls)}));""",
                    """          const candidates = slots.slice(0, 8).map((row) => ({cls: row.cls.slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            y: Math.round(row.box.top + row.box.height / 2),
            head_bottom: Math.round(headBottom)}));""", 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
