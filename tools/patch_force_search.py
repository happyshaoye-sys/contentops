"""pick_any 时必须强制搜一次。

否则弹层默认列表里第一条正经卡片就让 has_target=true，needSearch 一直为 false，
搜索框压根没填，挑中的永远是默认列表第一条。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      const needSearch = !ready.has_target && searchTries < 4
        && (waited === 2 || (waited > 2 && waited % 10 === 2));"""
new = """      // 第一搜无条件做：pick_any 下 has_target 一开始就为真，靠它判断就永远不会去填搜索框
      const needSearch = (searchTries === 0 && waited >= 2)
        || (!ready.has_target && searchTries < 4 && waited > 2 && waited % 10 === 2);"""
assert old in text, "needSearch 锚点没找到"
text = text.replace(old, new, 1)

# 搜完清掉“已点过”的标记，好让 pick 用新的列表重新挑
old_pick = """      const needSearch ="""
text = text.replace("""      if (searchTries > 0 && ready.has_target && ready.count === 0) {""",
                    """      if (searchTries > 0 && ready.has_target && ready.count === 0) {""", 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
