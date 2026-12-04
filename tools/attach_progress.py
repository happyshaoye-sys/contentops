"""看最近一条 rpa_queue 的实时进度（claimed 阶段也能看，进度存在 result.progress 里）。

用法：python tools/attach_progress.py [轮数] [间隔秒]
"""

import io
import json
import sqlite3
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 1
gap = int(sys.argv[2]) if len(sys.argv) > 2 else 15

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT rpa_id, action, status, updated_at, result FROM rpa_queue "
    "WHERE action='attach_basic_video' ORDER BY updated_at DESC LIMIT 1").fetchone()
connection.close()

if row is None:
    print("没有 attach_basic_video 记录")
    sys.exit(0)

try:
    result = json.loads(row["result"] or "{}")
except json.JSONDecodeError:
    result = {}

print(f"{row['rpa_id']} {row['status']} {str(row['updated_at'])[:19]}")
for step in result.get("progress") or []:
    print(f"  [{'ok' if step.get('ok') else '--'}] {step.get('name')}: {str(step.get('detail'))[:160]}")
if result.get("message"):
    print("  msg:", str(result["message"])[:600])
print("  状态:", row["status"])
