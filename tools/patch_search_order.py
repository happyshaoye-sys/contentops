"""搜索顺序：给了视频ID且要「直接挑第一条」时，第一次就用视频ID搜（否则会先按商品ID搜出该商品全部视频，
pick_any 挑到的是最早那条）。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """        // 奇数次按商品ID，偶数次按视频ID（有备用词时）
        const searchWord = (searchTries % 2 === 1 || !searchAlt) ? productId : searchAlt;"""
new = """        // 指定了视频ID且要「直接挑第一条」时，第一次就用视频ID（商品ID会把该商品所有视频搜出来，挑错）
        const videoFirst = Boolean(searchAlt) && pickAny;
        const searchWord = videoFirst
          ? (searchTries === 1 ? searchAlt : productId)
          : ((searchTries % 2 === 1 || !searchAlt) ? productId : searchAlt);"""
assert old in text, "搜索顺序锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
