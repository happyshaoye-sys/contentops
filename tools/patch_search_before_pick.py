"""pick_any 下必须先搜完再选：第一搜提前到第 1 拍，且 pick 分支要等 searchTries>0。

否则弹层一开，第 1 拍就把默认列表第一条选走了（本轮又挂了一条 eb1fc7）。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      const needSearch = (searchTries === 0 && waited >= 2)
        || (!ready.has_target && searchTries < 4 && waited > 2 && waited % 10 === 2);"""
new = """      const needSearch = (searchTries === 0 && waited >= 1)
        || (!ready.has_target && searchTries < 4 && waited > 2 && waited % 10 === 2);"""
assert old in text, "needSearch 锚点没找到"
text = text.replace(old, new, 1)

old_pick = """      const listReady = Boolean(ready && ready.has_target);
      if (listReady && !cardClickedOnce) {"""
new_pick = """      const listReady = Boolean(ready && ready.has_target);
      // pick_any 时先让搜索跑完再选，否则选的是弹层默认列表第一条
      if (listReady && !cardClickedOnce && (!pickAny || searchTries > 0)) {"""
assert old_pick in text, "pick 锚点没找到"
text = text.replace(old_pick, new_pick, 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
