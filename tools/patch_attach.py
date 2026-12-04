"""一次性补丁：attach 流程按「去扩展名主干」匹配卡片名 + 关键节点写进度。"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 两处「按名字找卡片」改成用主干（args 传 wantStem）
text = text.replace("args: [wantName],", "args: [wantStem],")

# 2) 关键节点插进度上报
text = text.replace(
    '''    if (!cellInfo.found) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_row",''',
    '''    progress("定位商品行", cellInfo.found,
      cellInfo.found ? `视频列下标 ${cellInfo.column}` : cellInfo.why);
    if (!cellInfo.found) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_no_row",''')

text = text.replace(
    "    if (!((menu || {}).result || {}).clicked) {",
    '    progress("点开视频上传菜单", Boolean(((menu || {}).result || {}).clicked), "视频上传");\n'
    "    if (!((menu || {}).result || {}).clicked) {")

text = text.replace(
    """    if (!injected.ok) {
      // 塞不进去不代表这条链路断了""",
    '''    progress("弹层塞本地文件", injected.ok,
      injected.ok ? "已塞入" : (injected.why || "未塞入，改走按名字选片"));
    if (!injected.ok) {
      // 塞不进去不代表这条链路断了''')

text = text.replace(
    "    if (!ready || !ready.found || !ready.count || ready.disabled) {",
    '''    progress("勾选成片", Boolean(ready && ready.count),
      `确认上传(${(ready && ready.count) || 0})｜${String(ready && ready.grid ? ready.grid.join(" / ") : "")}`.slice(0, 180));
    if (!ready || !ready.found || !ready.count || ready.disabled) {''')

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text,
      "| wantStem refs:", text.count("wantStem"),
      "| progress calls:", text.count("progress("))
