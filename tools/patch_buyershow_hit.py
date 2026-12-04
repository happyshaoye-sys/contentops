"""把 hit 提到 if 外面（verify_only 时注入块被跳过，hit 未定义会让整条动作报错）。"""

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


sub("""    let state2 = {};
    if (verifyOnly) {""",
    """    let state2 = {};
    let hit = null;
    if (verifyOnly) {""", "声明 hit")

sub("""    const hit = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};""",
    """    hit = rows.find((row) => row.ok) || rows[0] || {ok: false, why: "没有返回"};""",
    "赋值 hit")

PATH.write_text(text, encoding="utf-8")
print("done")
