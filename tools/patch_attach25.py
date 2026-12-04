"""补丁：点卡片时优先选「内部含 <img>（缩略图）」的那层，避免点到带 tooltip 的文件名标题。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """            const target = cards
              .filter((node) => textOf(node).includes(stem))
              .sort((left, right) => {"""
new = """            const target = cards
              .filter((node) => textOf(node).includes(stem))
              .filter((node) => node.querySelector("img"))
              .sort((left, right) => {"""
if old in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| prefer img:", '.filter((node) => node.querySelector("img"))' in text)
