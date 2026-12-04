"""空坑位定位要按「商品视频」小标题定位那一排（右侧抽屉里主图/白底图/视频共用类名，
只按类名挑会挑到图片坑位，下拉出的是「图片编辑」）。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const slots = [...document.querySelectorAll(
            "[class*='ImageItem_imageItem'], [class*='material-image-item']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              return box.left > window.innerWidth * 0.4 && box.width >= 60 && box.height >= 60;
            })"""
new = """          const visible = (node) => Boolean(node && node.getBoundingClientRect().width > 2);
          const textOf0 = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
          // 先按「商品视频」标题定位它下面那一排：右侧抽屉里主图/白底图/透明图/视频共用同一套类名
          const head = [...document.querySelectorAll("div, span, h3, h4, p")]
            .filter(visible).filter((node) => /^商品视频/.test(textOf0(node)))
            .sort((left, right) => textOf0(left).length - textOf0(right).length)[0];
          const headBottom = head ? head.getBoundingClientRect().bottom : 0;
          const slots = [...document.querySelectorAll(
            "[class*='ImageItem_imageItem'], [class*='material-image-item']")]
            .filter(visible)
            .filter((node) => {
              const box = node.getBoundingClientRect();
              if (box.left <= window.innerWidth * 0.4 || box.width < 60 || box.height < 60) return false;
              // 有标题时只认它下面 300px 以内的那一排
              if (headBottom) return box.top >= headBottom - 10 && box.top <= headBottom + 300;
              return true;
            })"""
assert old in text, "slotHover 锚点没找到"
text = text.replace(old, new, 1)

# 把标题位置也带出去，方便下一轮排查
text = text.replace("""          return {ok: true, candidates, cls: empty.cls.slice(0, 56),""",
                    """          return {ok: true, candidates, head_bottom: Math.round(headBottom), cls: empty.cls.slice(0, 56),""", 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
