"""提交循环加点击次数上限：每拍都重试会把「确认上传」连点好几次（真有多步确认时会重复提交）。
确认上传/无需优化各自最多点 2 次，还不行就带着 trace 收工。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      if (hasSkip && !skipOptimize.clicked) {
        // 被检测出要优化：这一页的真正提交口是「无需优化，直接上传」
        skipOptimize = await clickText(["无需优化，直接上传", "无需优化,直接上传", "无需优化", "直接上传"]);
      } else if (hasConfirm && !confirmClick.closed) {
        confirmClick = await clickText(["确认上传"]);
      } else if (!hasConfirm && !hasSkip) {"""
new = """      if (hasSkip && skipTries < 2) {
        // 被检测出要优化：这一页的真正提交口是「无需优化，直接上传」
        skipTries += 1;
        skipOptimize = await clickText(["无需优化，直接上传", "无需优化,直接上传", "无需优化", "直接上传"]);
      } else if (hasConfirm && confirmTries < 2) {
        // 没在优化页就点「确认上传(N)」；最多点两次，避免卡在某一页时反复提交
        confirmTries += 1;
        confirmClick = await clickText(["确认上传"]);
      } else if (!hasConfirm && !hasSkip) {"""
assert old in text
text = text.replace(old, new, 1)

old_decl = """    let submitTrace = [];
    let submitDone = false;"""
new_decl = """    let submitTrace = [];
    let submitDone = false;
    let confirmTries = 0;
    let skipTries = 0;"""
assert old_decl in text
text = text.replace(old_decl, new_decl, 1)

PATH.write_text(text, encoding="utf-8")
print("ok")
