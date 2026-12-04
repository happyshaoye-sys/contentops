"""看队列里最近任务的状态（简洁版，便于反复轮询）。用法：python tools/q.py [action]"""

import sqlite3
import sys

action = sys.argv[1] if len(sys.argv) > 1 else ""
conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
sql = "SELECT action, status, claimed_by, created_at, updated_at FROM rpa_queue"
params = ()
if action:
    sql += " WHERE action=?"
    params = (action,)
sql += " ORDER BY created_at DESC LIMIT 6"
for row in conn.execute(sql, params):
    print(f"{row['action']:26s} {row['status']:8s} claimed_by={row['claimed_by'] or '-':10s} "
          f"{row['created_at']} -> {row['updated_at']}")
