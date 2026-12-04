"""把 verify_only 的 else 块补完整（上一步开块没闭合，导致语法错误）。

结构改成：
    let state2 = {};
    if (verifyOnly) { steps.push(...) }
    else {  上传相关全部  }
    ...回查...
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


# ① 把 state2 提前，并保留 else 开块
sub("""    if (verifyOnly) {
      steps.push({name: "只读回查", ok: true, detail: "跳过上传，仅按关键词回查"});
    } else {""",
    """    let state2 = {};
    if (verifyOnly) {
      steps.push({name: "只读回查", ok: true, detail: "跳过上传，仅按关键词回查"});
    } else {""", "state2 提前")

# ② 去掉后面重复的 let state2 与 verifyOnly 条件
sub("""    let state2 = {};
    for (let tick = 0; tick < (verifyOnly ? 0 : 20); tick += 1) {""",
    """    for (let tick = 0; tick < 20; tick += 1) {""", "去重 state2")

# ③ 在「等待上传完成」之后闭合 else 块
sub("""    progress("等待上传完成", (state2.uploaded || 0) >= urls.length,
      `已上传 ${state2.uploaded || 0}/${urls.length} 张｜${String(state2.sample || "").slice(0, 80)}`);""",
    """    progress("等待上传完成", (state2.uploaded || 0) >= urls.length,
      `已上传 ${state2.uploaded || 0}/${urls.length} 张｜${String(state2.sample || "").slice(0, 80)}`);
    }""", "闭合 else")

PATH.write_text(text, encoding="utf-8")
print("done")
