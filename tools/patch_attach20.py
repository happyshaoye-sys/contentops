"""关键修复：命中的是「文件名标题」层，真正的可点区域是缩略图 <img>；点缩略图中心。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """            if (target) {
              const box = target.getBoundingClientRect();
              const px = box.left + box.width / 2;
              const py = box.top + Math.min(box.height * 0.4, box.height - 10);
              const at = document.elementFromPoint(px, py) || target;"""
new = """            if (target) {
              // 命中的常是「文件名标题」那一层（VideoList--card-title），
              // 真正可点的是缩略图 <img>，所以取它的中心坐标。
              const thumb = target.querySelector("img") || target;
              const box = thumb.getBoundingClientRect();
              const px = box.left + box.width / 2;
              const py = box.top + box.height / 2;
              const at = document.elementFromPoint(px, py) || thumb;"""
if old in text:
    text = text.replace(old, new, 1)

old2 = """              if (typeof at.click === "function") at.click();
              if (at !== target && typeof target.click === "function") target.click();"""
new2 = """              if (typeof at.click === "function") at.click();
              if (at !== thumb && typeof thumb.click === "function") thumb.click();
              if (at !== target && typeof target.click === "function") target.click();"""
if old2 in text:
    text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| thumb:", "const thumb = target.querySelector" in text)
