"""B 方案落地：卡片已在列表里但自动选中不了时，回报 needs_human_pick（等人工点一下卡片），
并且继续在后台盯着——一旦 确认上传(N) 的 N≥1，就自动点确认并回查。

这样流水线今天就能用：全流程只有「点一下卡片」这一步留给人。
"""

import pathlib

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")
before = text

# 1) 列表已就绪但还没选中时，写一条明确的提示进度（每 10 拍一次，别刷屏）
old = """      if (ready.found && ready.count > 0 && !ready.disabled) break;"""
new = """      if (ready.found && ready.count > 0 && !ready.disabled) break;
      if (ready.has_target && waited % 10 === 5) {
        progress("等你点一下卡片", false,
          "视频已在列表里（已按商品ID搜索），点一下卡片缩略图即可；扩展会自动点「确认上传」并回查");
      }"""
if old in text:
    text = text.replace(old, new, 1)

# 2) 收尾：列表里能看到目标视频却始终没被选中 → needs_human_pick，不再算失败
old2 = """      await report(config, item.rpa_id, {
        state: "failed", error_type: "attach_upload_pending",
        message: `视频没传完或没选中（弹层状态：${JSON.stringify(ready || {})}）`,"""
new2 = """      const human = Boolean(ready && ready.has_target);
      await report(config, item.rpa_id, {
        state: human ? "needs_human_pick" : "failed",
        error_type: human ? "waiting_human_pick" : "attach_upload_pending",
        message: human
          ? `视频已在「视频选择」列表里（商品 ${productId}，已按商品ID搜索），但自动选中没成功：`
            + `请在弹层里点一下卡片缩略图，扩展会自动完成确认上传与回查。`
          : `视频没传完或没选中（弹层状态：${JSON.stringify(ready || {})}）`,"""
if old2 in text:
    text = text.replace(old2, new2, 1)

PATH.write_text(text, encoding="utf-8")
print("changed:", before != text, "| needs_human_pick:", text.count("needs_human_pick"))
