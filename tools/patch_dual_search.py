"""弹层搜索改成两段式：优先按商品ID搜，找不到再按视频ID搜（两条交替，最多 4 次）。

search_key 不再直接顶替商品ID，而是当「备用关键词」（视频ID）。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old_var = """  const searchKey = String(payload.search_key || productId);"""
new_var = """  // 备用搜索词（视频ID）：弹层里商品ID搜不到时再用它
  const searchAlt = String(payload.search_key || "");"""
assert old_var in text
text = text.replace(old_var, new_var, 1)

old_call = """        const searched = await searchDialog(searchKey, searchTries === 1 ? "首搜" : "重搜");"""
new_call = """        // 奇数次按商品ID，偶数次按视频ID（有备用词时）
        const searchWord = (searchTries % 2 === 1 || !searchAlt) ? productId : searchAlt;
        const searched = await searchDialog(searchWord, searchTries === 1 ? "首搜" : "重搜");"""
assert old_call in text
text = text.replace(old_call, new_call, 1)

old_prog = """          `第 ${searchTries} 次填「${searchKey}」→ 框内「${String(searched.value || "")}」`"""
new_prog = """          `第 ${searchTries} 次填「${searchWord}」${searchWord === searchAlt ? "（视频ID）" : "（商品ID）"}`
          + `→ 框内「${String(searched.value || "")}」`"""
assert old_prog in text
text = text.replace(old_prog, new_prog, 1)

text = text.replace("""`视频已在「视频选择」列表里（商品 ${productId}，已按商品ID搜索），但自动选中没成功：`""",
                    """`视频已在「视频选择」列表里（商品 ${productId}，已按商品ID/视频ID搜索），但自动选中没成功：`""", 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
