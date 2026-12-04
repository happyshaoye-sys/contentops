"""空坑位选择器定稿：`VideoMaterial_addVideoItem__*`（运营从 DevTools 抓的）。

右侧抽屉「商品视频」里的 5 个坑位：已有视频的是 `.next-box`，空的 4 个是
`div.VideoMaterial_addVideoItem__z2PX[aria-haspopup=true]`，悬停浮出「AI视频制作 / 视频上传」。
之前用的 ImageItem/material-image-item 其实是表格「主图」列的类名，所以一直悬到图片那排。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

start = text.index("          const right = (box) => box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;")
end = text.index("          const empty = slots[0];", start)

new = '''          // 空视频坑位：VideoMaterial_addVideoItem__*（运营 DevTools 抓的真实类名）
          const raw = [...document.querySelectorAll("[class*='VideoMaterial_addVideoItem']")]
            .filter(visible)
            .map((node) => ({node, box: node.getBoundingClientRect()}))
            .filter((row) => row.box.width >= 60 && row.box.height >= 60)
            .sort((left, right2) => left.box.left - right2.box.left);
          const candidates = raw.slice(0, 6).map((row) => ({
            cls: String(row.node.className || "").slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            y: Math.round(row.box.top + row.box.height / 2),
            w: Math.round(row.box.width), h: Math.round(row.box.height),
            head_bottom: Math.round(headBottom)}));
          const slots = raw;
'''
text = text[:start] + new + text[end:]

# 旧的 candidates 生成（slots.map…）已经不需要，删掉避免重复声明
old_dup = """          const candidates = slots.slice(0, 8).map((row) => ({cls: row.cls.slice(0, 56),
            x: Math.round(row.box.left + row.box.width / 2),
            y: Math.round(row.box.top + row.box.height / 2),
            head_bottom: Math.round(headBottom),
            below_head: Math.round(row.box.top) >= Math.round(headBottom) - 6}));
"""
if old_dup in text:
    text = text.replace(old_dup, "", 1)
    print("  去掉重复的 candidates 生成")

PATH.write_text(text, encoding="utf-8")
print("ok")
