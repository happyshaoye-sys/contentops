"""补丁：弹层搜索框用商品 ID（全名搜不到），卡片名按前缀匹配（DOM 里名字是截断的）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 搜索框填商品 ID（实测：填完整文件名搜不到，填商品ID能出来）
text = text.replace("          args: [wantStem],\n          func: (stem) => {\n            const input",
                    "          args: [productId],\n          func: (stem) => {\n            const input")

# 2) 卡片名在 DOM 里是截断的（形如 1068905091417-f8...），用前缀匹配
text = text.replace('const wantStem = wantName.replace(/\\.[A-Za-z0-9]{1,5}$/, "");',
                    'const wantStem = wantName.replace(/\\.[A-Za-z0-9]{1,5}$/, "").slice(0, 16);')

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text,
      "| search args productId:", "args: [productId]" in text,
      "| stem slice:", "slice(0, 16)" in text)
