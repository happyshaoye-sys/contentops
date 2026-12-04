"""单测：apply_platform_status 现在只写说明、不改状态；额度仍然落库。"""

import json
import sqlite3
import sys
import uuid

sys.path.insert(0, ".")
from datetime import datetime, timezone

from contentops import db, submissions

SHOP = "simstatus"
conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
now = datetime.now(timezone.utc).isoformat(timespec="seconds")

cases = [("opp-pass", {"审核中": 8, "已通过": 2}), ("opp-reject", {"审核中": 9, "未通过": 1})]
problems = []
conn.execute("DELETE FROM submissions WHERE shop_id=?", (SHOP,))
for opportunity_id, _ in cases:
    conn.execute(
        "INSERT INTO submissions (submission_id, module, shop_id, target_key, target_label, item_id, status,"
        " labels, page_index, match_count, matched_items, detail, opportunity_id, batch_id, created_at, updated_at)"
        " VALUES (?, 'opportunity', ?, ?, ?, '', 'submitted', 0, 0, 10, '[]', '{}', ?, 'b1', ?, ?)",
        (uuid.uuid4().hex, SHOP, opportunity_id, opportunity_id, opportunity_id, now, now))
conn.commit()

facts = {"rows": [{"opportunityId": oid, "counts": counts} for oid, counts in cases],
         "quota": {"limit": 200, "used": 67, "remaining": 133}}
with db.connect() as connection:
    updated = submissions.apply_platform_status(connection, SHOP, "opportunity", facts)
    rows = {row["opportunity_id"]: row for row in connection.execute(
        "SELECT opportunity_id, status, detail FROM submissions WHERE shop_id=?", (SHOP,))}
    quota_used = db.get_setting(connection, "platform_quota_used", 0)

print(f"更新 {updated} 条")
for opportunity_id, counts in cases:
    row = rows[opportunity_id]
    ok_status = row["status"] == "submitted"
    detail = json.loads(row["detail"] or "{}")
    ok_note = "平台审核" in str(detail.get("message") or "")
    print(f"{'ok  ' if ok_status else 'FAIL'}  {opportunity_id} 状态保持提报状态 → {row['status']}")
    print(f"{'ok  ' if ok_note else 'FAIL'}  {opportunity_id} 审核明细写进说明 → {detail.get('message')}")
    if not ok_status:
        problems.append(f"{opportunity_id}-status")
    if not ok_note:
        problems.append(f"{opportunity_id}-note")
ok_quota = int(quota_used or 0) == 67
print(f"{'ok  ' if ok_quota else 'FAIL'}  平台额度落库 used={quota_used}")
if not ok_quota:
    problems.append("quota")

conn.execute("DELETE FROM submissions WHERE shop_id=?", (SHOP,))
conn.execute("DELETE FROM settings WHERE key LIKE 'platform_quota_%'")
conn.commit()
conn.close()
print()
print("全部通过" if not problems else f"不通过：{problems}")
