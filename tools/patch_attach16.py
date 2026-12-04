"""补丁：真鼠标点选时把 iframe 的 CSS 缩放比算进去（弹层可能有 transform/scale，直接加坐标会点偏）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """          const rect = frame.getBoundingClientRect();
          return {x: Math.round(rect.left), y: Math.round(rect.top)};
        },
      }).catch(() => []);
      const base = (frameOffset || {}).result;
      if (!base) return {ok: false, why: "主帧里没找到弹层 iframe"};"""
new = """          const rect = frame.getBoundingClientRect();
          const innerWidth = frame.offsetWidth || rect.width || 1;
          return {x: Math.round(rect.left), y: Math.round(rect.top),
            scale: Number((rect.width / innerWidth).toFixed(3)) || 1};
        },
      }).catch(() => []);
      const base = (frameOffset || {}).result;
      if (!base) return {ok: false, why: "主帧里没找到弹层 iframe"};"""
if old in text:
    text = text.replace(old, new, 1)

text = text.replace(
    "        const coverX = Math.round(base.x + cover.x);\n        const coverY = Math.round(base.y + cover.y);",
    "        const scale = Number(base.scale || 1);\n"
    "        const coverX = Math.round(base.x + cover.x * scale);\n"
    "        const coverY = Math.round(base.y + cover.y * scale);")
text = text.replace(
    "        const x = Math.round(base.x + target.x);\n        const y = Math.round(base.y + target.y);",
    "        const x = Math.round(base.x + target.x * scale);\n"
    "        const y = Math.round(base.y + target.y * scale);")
text = text.replace(
    "return {ok: true, x, y, boxed: Boolean(box && box.w > 4), cover: {x: coverX, y: coverY}};",
    "return {ok: true, x, y, scale, boxed: Boolean(box && box.w > 4),"
    " cover: {x: coverX, y: coverY}};")

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| scale uses:", text.count("* scale"))
