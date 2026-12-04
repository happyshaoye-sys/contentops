"""看素材库清理这条任务的回执（action=materials_cleanup）。

用法：python tools/cleanup_facts.py [键...]
"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

keys = sys.argv[1:] or ["failed", "deleted", "steps", "remaining"]

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT status, updated_at, result FROM rpa_queue WHERE action='materials_cleanup' "
    "ORDER BY updated_at DESC LIMIT 1").fetchone()
connection.close()

if row is None:
    print("没有 materials_cleanup 记录")
    sys.exit(0)

try:
    result = json.loads(row["result"] or "{}")
except json.JSONDecodeError:
    result = {"message": "(JSON 截断)"}

facts = result.get("facts") or {}
print(f"{row['status']} {str(row['updated_at'])[:19]}")
print("message:", str(result.get("message"))[:300])
if result.get("error_type"):
    print("error_type:", result["error_type"])
print("facts keys:", list(facts.keys()))
for key in keys:
    value = facts.get(key)
    print(f"\n[{key}]")
    print(json.dumps(value, ensure_ascii=False)[:2500] if value is not None else "(空)")
