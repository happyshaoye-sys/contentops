"""核对：台账里 marked 已提报的商机，是否有对应的提报任务记录（避免虚标）。"""

import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
print("== 提报任务（最近 12 条）==")
for row in conn.execute(
        "SELECT created_at, action, status, claimed_by, payload, result FROM rpa_queue"
        " WHERE action IN ('opportunity_submit','opportunity_api_submit')"
        " ORDER BY created_at DESC LIMIT 12"):
    try:
        payload = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    try:
        result = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        result = {}
    print(f"  {row['created_at']} {row['action']:24s} {row['status']:8s} "
          f"target={payload.get('target_key')} items={len(payload.get('item_ids') or [])} "
          f"→ {str(result.get('message'))[:70]}")

print("\n== 台账里 submitted/approved 的商机 ==")
for row in conn.execute(
        "SELECT target_key, status, match_count, updated_at FROM submissions"
        " WHERE module='opportunity' AND status IN ('submitted','approved')"
        " ORDER BY updated_at DESC LIMIT 10"):
    print(f"  {row['target_key']} · {row['status']} · {row['match_count']} 件 · {row['updated_at']}")
