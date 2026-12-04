"""查最近 N 条内容发布任务的状态与结果摘要（批量执行时用）。

用法：python tools/batch_status.py [条数]
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 6
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, task_id, status, created_at, updated_at, result FROM rpa_queue"
    " WHERE action='content_publish' ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
for row in rows:
    result = json.loads(row["result"] or "{}")
    facts = result.get("facts") or {}
    steps = facts.get("steps") or []
    failed = [step["name"] for step in steps if not step.get("ok")]
    print(f"{row['created_at'][11:19]}→{str(row['updated_at'])[11:19]} {row['status']:<8} "
          f"task={row['task_id'][:10]} form={facts.get('form', '?')} "
          f"步数={len(steps)} 失败={len(failed)}")
    print(f"   {str(result.get('message'))[:160]}")
    if failed:
        print(f"   失败项：{'、'.join(failed)}")
