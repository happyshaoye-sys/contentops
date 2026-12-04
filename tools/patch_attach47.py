"""卡片定位要排除上传面板（第二版：按实际文本打补丁）。

上传面板里也有刚上传的文件名，而且带 input[type=file]，于是「文字含主干的最小节点」命中的是
`VideoUploader_local_upload` 那块，点它当然选不中。四处定位统一加两条：排除 file input、必须有图。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

target = '.filter((node) => node.querySelector("img") || node.querySelector(\'input[type="checkbox"]\'))'
extra = ('\n              .filter((node) => !node.querySelector(\'input[type="file"]\'))   '
         '// 上传面板里也有文件名，但它带 file input，不是卡片')

count = text.count(target)
print("找到的 filter 行数：", count)
for expect in (4, 3, 5):
    if count == expect:
        break
new_text = text.replace(target, target + extra)
PATH.write_text(new_text, encoding="utf-8")
print("已加排除条件：", count, "处")

# 审核中就别去点
old_pick = """      const listReady = Boolean(ready && ready.has_target);
      if (listReady && !cardClickedOnce) {"""
new_pick = """      const listReady = Boolean(ready && ready.has_target);
      if (listReady && ready.reviewing) {
        // 新上传的素材先是「审核中」，点它只会弹提示层；等过审后再跑第二段即可
        progress("素材审核中", false, "列表里的成片还在审核中/转码中，这次不点；过审后重跑第二段");
        break;
      }
      if (listReady && !cardClickedOnce) {"""
if old_pick in new_text:
    new_text = new_text.replace(old_pick, new_pick, 1)
    PATH.write_text(new_text, encoding="utf-8")
    print("已加「审核中不点」分支")
else:
    print("！！没找到 pick 锚点")
