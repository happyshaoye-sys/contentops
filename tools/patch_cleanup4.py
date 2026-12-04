"""删完之后的校验改成「非保留卡片数量有没有变少」。

原来拿 target.text.split(" ")[0] 当标识，那是时长「0:12」，每张视频卡片都有，
所以永远判定「还在」，白跑一轮。
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("product-page-extension/background.js")
text = PATH.read_text(encoding="utf-8")

old = """      const after = await listCards();
      const gone = !(after.cards || []).some((row) => row.text.includes(target.text.split(" ")[0]));
      deleted.push({card: target.text, clicked, confirmed, gone});
      progress("删除副本", gone, `${target.text.slice(0, 40)} → ${gone ? "已消失" : "还在"}`
        + `${confirmed.ok ? "" : `｜确认弹窗：${confirmed.why || "没点到"}`}`.slice(0, 180));
      if (!gone) break;"""
new = """      const after = await listCards();
      const nonKeepCount = (snapshotRows) => (snapshotRows.cards || [])
        .filter((row) => !keepShorts.some((name) => row.text.includes(name))).length;
      const beforeCount = nonKeepCount(snapshot);
      const afterCount = nonKeepCount(after);
      const gone = afterCount < beforeCount;
      deleted.push({card: target.text, clicked, confirmed, gone,
        before: beforeCount, after: afterCount});
      progress("删除副本", gone,
        `${target.text.slice(0, 34)} → 副本 ${beforeCount} → ${afterCount}`
        + `${gone ? "（已删掉一条）" : "（数量没变，可能没真删）"}`
        + `${confirmed.ok ? "" : `｜确认弹窗：${confirmed.why || "没点到"}`}`.slice(0, 180));
      if (!gone) break;"""
assert old in text, "锚点没找到"
text = text.replace(old, new, 1)
PATH.write_text(text, encoding="utf-8")
print("ok")
