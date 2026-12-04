"""打印最近一次内容发布的逐字段步骤详情（排查按钮点不到/字段没填上）。

用法：
  python tools/last_publish_steps.py            # 全部步骤
  python tools/last_publish_steps.py 添加商品    # 只看名字里含关键字的步骤
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
keyword = sys.argv[1] if len(sys.argv) > 1 else ""
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT result, updated_at FROM rpa_queue WHERE action='content_publish'"
    " ORDER BY updated_at DESC LIMIT 1").fetchone()
if row is None:
    print("还没有内容发布记录")
    sys.exit(0)
print("时间：", row["updated_at"])
result = json.loads(row["result"] or "{}")
facts = result.get("facts") or {}
print("回执：", str(result.get("message"))[:300])
print()
for step in facts.get("steps") or []:
    if keyword and keyword not in step["name"]:
        continue
    print(("[OK]  " if step["ok"] else "[FAIL]") + step["name"])
    print("      ", step["detail"][:1400])
