"""选片只能在「视频选择」弹层帧里找卡片。

pick_any 跳过文件名匹配后，readState 在主帧（素材中心表格）里把主图格子当成了卡片，
返回 count=-1，于是五种点法全打空。三处注入统一加守卫：不是 video-selector 帧就直接返回。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

guard_null = '            if (!/video-selector/.test(location.href)) return null;\n'
pairs = [
    ("""          func: (stem, pickAnyFlag) => {""",
     """          func: (stem, pickAnyFlag) => {
""" + guard_null, "readState"),
    ("""          func: (stem, action, pickAnyFlag) => {""",
     """          func: (stem, action, pickAnyFlag) => {
            if (!/video-selector/.test(location.href)) return {ok: false, why: "不是弹层帧"};
""", "act"),
    ("""          func: (label, pickAnyFlag) => {""",
     """          func: (label, pickAnyFlag) => {
""" + guard_null, "locate"),
]

for old, new, label in pairs:
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")

PATH.write_text(text, encoding="utf-8")
print("ok")
