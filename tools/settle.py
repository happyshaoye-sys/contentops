"""联调后收尾：把卡在 queued 的商机复位、每商机上限恢复为 5、扩展版本门槛与已装版本对齐。"""

import io
import json
import re
import sqlite3
from datetime import datetime, timezone

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
now = datetime.now(timezone.utc).isoformat(timespec="seconds")

# 1) 卡在 queued 但队列里已经没有对应任务的商机 → 退回 candidate
stuck = list(conn.execute(
    "SELECT submission_id, target_key FROM submissions"
    " WHERE module='opportunity' AND status='queued'"
    "   AND NOT EXISTS (SELECT 1 FROM rpa_queue q"
    "                   WHERE q.status IN ('queued','claimed')"
    "                     AND json_extract(q.payload,'$.submission_id')=submissions.submission_id)"))
for row in stuck:
    conn.execute("UPDATE submissions SET status='candidate', updated_at=? WHERE submission_id=?",
                 (now, row["submission_id"]))
print(f"复位卡住的商机 {len(stuck)} 条")
for row in stuck:
    print("  ", row["target_key"])

# 2) 每商机提报上限恢复成文档默认值 5
conn.execute("UPDATE settings SET value=? WHERE key='opportunity_per_trend'", (json.dumps(5),))
print("opportunity_per_trend 恢复为 5")
conn.commit()

# 3) 扩展版本门槛与磁盘上的 manifest 对齐到已安装的 2.24.0
man = r"product-page-extension/manifest.json"
data = json.load(io.open(man, encoding="utf-8"))
data["version"] = "2.24.0"
json.dump(data, io.open(man, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("manifest version ->", data["version"])

path = "contentops/const.py"
text = io.open(path, encoding="utf-8").read()
text, count = re.subn(r'EXTENSION_MIN_VERSION = "[^"]*"', 'EXTENSION_MIN_VERSION = "2.24.0"', text)
io.open(path, "w", encoding="utf-8", newline="").write(text)
print(f"EXTENSION_MIN_VERSION -> 2.24.0（替换 {count} 处）")
