"""视频位判据排除空坑位：`placeholder-src` 的占位图不是视频。

3.69.3 为了认出「背景图渲染的缩略图」把 ImageItem/multiMedia 也算成素材，
结果清零后的空坑位（placeholder-src）被当成「已有视频」，流程直接跳过上传。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """        const boxes = [...cell.querySelectorAll("[class*='ImageItem'], [class*='imageItem'], [class*='multiMedia']")]
          .filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 40 && box.height >= 40;
          }).map((node) => ({tag: node.tagName.toLowerCase(),"""
new = """        const boxes = [...cell.querySelectorAll("[class*='ImageItem'], [class*='imageItem'], [class*='multiMedia']")]
          .filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 40 && box.height >= 40;
          })
          // 空坑位的占位图（placeholder-src）不是视频；清零后的商品不能被判成「已有视频」
          .filter((node) => !/placeholder-src/.test(String(node.className || "")))
          .map((node) => ({tag: node.tagName.toLowerCase(),"""
assert old in text, "boxes 锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
