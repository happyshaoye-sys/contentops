"""看最近的中台操作日志（排查执行端为什么没领任务）。

用法：
  python tools/tail_log.py            # 最近 25 条
  python tools/tail_log.py 60         # 最近 60 条
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 25
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
names = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
print("表：", "、".join(sorted(names)))
table = "execution_logs" if "execution_logs" in names else ""
if not table:
    sys.exit(0)
columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
print(f"{table} 列：", "、".join(columns))
rows = connection.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
for row in reversed(rows):
    data = dict(row)
    stamp = str(data.get("created_at") or data.get("at") or "")[11:19]
    print(f"{stamp} {data.get('module', '')}·{data.get('action', '')} {data.get('result', '')}"
          f" | {str(data.get('detail') or data.get('message') or '')[:150]}")
