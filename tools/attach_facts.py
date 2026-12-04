"""把最近一条 attach 回执的 facts 整段打印出来（含 card_pick / search_log / list_log）。

用法：python tools/attach_facts.py [行数=1]
"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 1

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, status, updated_at, result FROM rpa_queue "
    "WHERE action='attach_basic_video' ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
connection.close()

for row in rows:
    try:
        result = json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        result = {"message": "(JSON 截断)"}
    print("=" * 90)
    print(f"{row['rpa_id']} {row['status']} {str(row['updated_at'])[:19]}")
    print("message:", str(result.get("message"))[:500])
    facts = result.get("facts") or {}
    print("facts keys:", list(facts.keys()))
    card_pick = facts.get("card_pick")
    if card_pick:
        print("\n--- card_pick ---")
        print(json.dumps(card_pick, ensure_ascii=False)[:4000])
    state = facts.get("state")
    if state:
        print("\n--- state ---")
        print(json.dumps(state, ensure_ascii=False)[:3000])
    for key in ("search_log", "list_log", "slot", "steps", "verify"):
        if facts.get(key):
            print(f"\n--- {key} ---")
            print(json.dumps(facts[key], ensure_ascii=False)[:3500])
