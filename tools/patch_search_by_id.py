"""pick_any / search_key 补丁（用正则，不依赖注释文本）。

1. 给四个注入函数加上 pickAnyFlag 形参（beats / readState / act / locate）；
2. 把卡片筛选里 `textOf(node).includes(stem)` / `includes(label)` 改成 `pickAnyFlag || …`；
3. 搜索关键词改成 searchKey；beats 里 has_target 认 pick_any。
"""

import io
import pathlib
import re
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label, count=1):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, count)
    print(f"  ✓ {label}")


sub("""  const wantName = String(payload.video_name || "") || fileName;""",
    """  const wantName = String(payload.video_name || "") || fileName;
  // 搜索框里填什么、以及要不要按文件名匹配卡片：按视频ID找素材时用 search_key + pick_any
  const searchKey = String(payload.search_key || productId);
  const pickAny = Boolean(payload.pick_any);""", "searchKey/pickAny 变量")

sub('const searched = await searchDialog(productId, searchTries === 1 ? "首搜" : "重搜");',
    'const searched = await searchDialog(searchKey, searchTries === 1 ? "首搜" : "重搜");', "搜索调用")
sub('`第 ${searchTries} 次填「${productId}」→ 框内「${String(searched.value || "")}」`',
    '`第 ${searchTries} 次填「${searchKey}」→ 框内「${String(searched.value || "")}」`', "搜索进度文案")

sub("""        args: [wantStem, cardClickedOnce],
        func: (stem, alreadyClicked) => {""",
    """        args: [wantStem, cardClickedOnce, pickAny],
        func: (stem, alreadyClicked, pickAnyFlag) => {""", "beats 形参")

sub("""          target: frameId ? {tabId, frameIds: [frameId]} : {tabId, allFrames: true},
          args: [wantStem],
          func: (stem) => {""",
    """          target: frameId ? {tabId, frameIds: [frameId]} : {tabId, allFrames: true},
          args: [wantStem, pickAny],
          func: (stem, pickAnyFlag) => {""", "readState 形参")

sub("""          target: {tabId, frameIds: [frameId]}, args: [wantStem, mode],
          func: (stem, action) => {""",
    """          target: {tabId, frameIds: [frameId]}, args: [wantStem, mode, pickAny],
          func: (stem, action, pickAnyFlag) => {""", "act 形参")

sub("""          target: {tabId, allFrames: true}, args: [wantStem],
          func: (label) => {""",
    """          target: {tabId, allFrames: true}, args: [wantStem, pickAny],
          func: (label, pickAnyFlag) => {""", "locate 形参")

before = text
text = re.sub(r"\.filter\(\(node\) => textOf\(node\)\.includes\(stem\)\)",
              ".filter((node) => pickAnyFlag || textOf(node).includes(stem))", text)
text = re.sub(r"\.filter\(\(node\) => textOf\(node\)\.includes\(label\)\)",
              ".filter((node) => pickAnyFlag || textOf(node).includes(label))", text)
print(f"  ✓ 卡片筛选改成 pickAnyFlag 感知：{len(before) - len(text)} 字节差")

sub("""          const hasTarget = stem ? cards.some((node) => textOf(node).includes(stem)) : false;""",
    """          const hasTarget = pickAnyFlag
            ? cards.some((node) => (node.querySelector("img") || node.querySelector('input[type="checkbox"]'))
              && !node.querySelector('input[type="file"]'))
            : (stem ? cards.some((node) => textOf(node).includes(stem)) : false);""", "has_target 认 pick_any")

PATH.write_text(text, encoding="utf-8")
print("extension ok")
