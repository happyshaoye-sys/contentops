"""补丁：attach 选片失败时留一张弹层截图（自动取证，省得反复猜列表状态）。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

old = """    progress("勾选成片", Boolean(ready && ready.count),"""
new = """    if (!(ready && ready.count)) {
      await snapShot(config, {tabId}, "attach-pick-failed").catch(() => "");
    }
    progress("勾选成片", Boolean(ready && ready.count),"""
if old in text and "attach-pick-failed" not in text:
    text = text.replace(old, new, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text)
