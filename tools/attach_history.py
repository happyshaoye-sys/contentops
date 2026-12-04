"""看 attach 相关任务的历史回执（最近 N 条）。

用法：python tools/attach_history.py [N] [--full]
"""

import io
import json
import sqlite3
import sys

# 控制台是 GBK，回执里有 ✓ 之类的字符
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

limit = 10
full = "--full" in sys.argv
for arg in sys.argv[1:]:
    if arg.isdigit():
        limit = int(arg)

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, action, status, created_at, updated_at, result FROM rpa_queue "
    "ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
connection.close()

for row in rows:
    try:
        result = json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        result = {"message": "(JSON 截断)"}
    facts = result.get("facts") or {}
    steps = " | ".join(f"{s.get('name')}={s.get('ok')}" for s in (result.get("progress") or []))
    print("=" * 78)
    print(f"{str(row['updated_at'])[:19]}  {row['status']:8} {row['action']}  {row['rpa_id']}")
    print(f"  msg: {str(result.get('message'))[:200]}")
    if result.get("error_type"):
        print(f"  err: {result.get('error_type')}")
    print(f"  steps: {steps[:220]}")
    if facts:
        slim = {k: v for k, v in facts.items() if k not in ("structure", "recorded")}
        print("  facts:", json.dumps(slim, ensure_ascii=False)[:1200])
        if full:
            if facts.get("recorded"):
                print("  recorded:", json.dumps(facts["recorded"], ensure_ascii=False)[:1500])
            if facts.get("structure"):
                print("  structure:", json.dumps(facts["structure"], ensure_ascii=False)[:1500])
