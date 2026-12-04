"""dump 某个动作最近一条回执的全部 facts。用法：python tools/action_facts.py buyershow_publish"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

action = sys.argv[1] if len(sys.argv) > 1 else "buyershow_publish"

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT status, updated_at, result FROM rpa_queue WHERE action=? ORDER BY updated_at DESC LIMIT 1",
    (action,)).fetchone()
connection.close()
if row is None:
    print("没有该动作的记录")
    raise SystemExit(0)
try:
    result = json.loads(row["result"] or "{}")
except json.JSONDecodeError:
    result = {"message": "(截断)"}
print(f"{row['status']} {str(row['updated_at'])[:19]}")
print("msg:", str(result.get("message"))[:300])
facts = result.get("facts") or {}
print("keys:", list(facts.keys()))
print(json.dumps(facts, ensure_ascii=False, indent=1)[:4000])
