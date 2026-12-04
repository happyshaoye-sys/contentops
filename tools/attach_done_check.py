"""把 attach_basic_video 的历史回执按时间倒序列出消息头（看 done 的那几条到底做了什么）。

用法：python tools/attach_done_check.py [数量]
"""

import json
import sqlite3
import sys

import io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 30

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
        result = {}
    facts = result.get("facts") or {}
    state = facts.get("state") or {}
    print(f"{str(row['updated_at'])[:19]} {row['status']:7} "
          f"count={state.get('count')} has_target={state.get('has_target')} "
          f"pick={str(facts.get('card_pick'))[:60]}")
    print(f"    msg: {str(result.get('message'))[:150]}")
