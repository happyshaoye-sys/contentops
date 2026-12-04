"""只打某个键的 facts（confirm_click / after_confirm / pick 这些）。

用法：python tools/facts_key.py confirm_click after_confirm pick
"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

keys = sys.argv[1:] or ["confirm_click"]

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT status, updated_at, result FROM rpa_queue WHERE action='attach_basic_video' "
    "ORDER BY updated_at DESC LIMIT 1").fetchone()
connection.close()

try:
    result = json.loads(row["result"] or "{}")
except json.JSONDecodeError:
    result = {}

facts = result.get("facts") or {}
print(f"{row['status']} {str(row['updated_at'])[:19]}")
for key in keys:
    value = facts.get(key)
    if value is None:
        print(f"\n[{key}] (空)")
        continue
    print(f"\n[{key}]")
    print(json.dumps(value, ensure_ascii=False)[:2500])
