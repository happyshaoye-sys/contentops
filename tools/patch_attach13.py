"""补丁：等列表里真的出现目标视频（卡片文字含成片名主干）再点选，而不是按固定节拍盲点。

实测：弹层里的视频列表要 1~2 分钟才把新素材渲染出来，固定节拍的点选全落在空列表上。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """      if ([6, 14, 22, 30, 38].includes(waited) && pickTries < 4) {"""
new = """      const listReady = (ready && Array.isArray(ready.grid) ? ready.grid : [])
        .some((line) => String(line).includes(wantStem));
      if (listReady && pickTries < 4) {"""
if old in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| listReady:", "listReady" in text)
