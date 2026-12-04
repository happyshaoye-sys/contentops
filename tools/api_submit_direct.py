"""直接构造一条「接口提报」测试任务（不经过商机池挑选，用于验证接口通道）。

用法：python tools/api_submit_direct.py [opportunity_id] [--items N]
默认取台账里第一个「有商机 ID 且有商品 ID」的商机。
"""

import json
import sqlite3
import sys
import uuid
from datetime import datetime, timezone

limit_items = 1
args = [value for value in sys.argv[1:] if not value.startswith("--")]
for value in sys.argv[1:]:
    if value.startswith("--items"):
        limit_items = int(value.split("=")[-1])

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
now = datetime.now(timezone.utc).isoformat(timespec="seconds")

# 1) 先把还在排队的商机任务作废，避免扩展先领到旧任务
stale = list(conn.execute(
    "SELECT rpa_id, action FROM rpa_queue WHERE status='queued' AND action LIKE 'opportunity%'"))
for row in stale:
    conn.execute("UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
                 (json.dumps({"state": "failed", "error_type": "cancelled",
                              "message": "联调前的旧任务，已作废"}, ensure_ascii=False), now, row["rpa_id"]))

# 2) 找一个可走接口的商机
target = None
if args:
    target = conn.execute(
        "SELECT * FROM submissions WHERE module='opportunity' AND opportunity_id=? LIMIT 1",
        (args[0],)).fetchone()
if target is None:
    for row in conn.execute(
            "SELECT * FROM submissions WHERE module='opportunity' AND opportunity_id<>''"
            " AND match_count>0 ORDER BY match_count DESC"):
        try:
            items = json.loads(row["matched_items"] or "[]")
        except (TypeError, ValueError):
            items = []
        if any(str(item.get("id") or "") for item in items):
            target = row
            break
if target is None:
    print("台账里没有可走接口的商机（需要 opportunity_id + 商品 ID）")
    raise SystemExit(1)

items = json.loads(target["matched_items"] or "[]")
item_ids = [str(item.get("id")) for item in items if str(item.get("id") or "")][:limit_items]
titles = [str(item.get("title") or "") for item in items][:limit_items]

payload = {
    "submission_id": target["submission_id"],
    "module": "opportunity",
    "target_key": target["target_key"],
    "target_label": target["target_label"],
    "opportunity_id": target["opportunity_id"],
    "item_ids": item_ids,
    "product_titles": titles,
    "limit": limit_items,
}
rpa_id = uuid.uuid4().hex
conn.execute("INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_submit', ?, 'queued', NULL, '', '{}', ?, ?)",
             (rpa_id, target["shop_id"], json.dumps(payload, ensure_ascii=False), now, now))
conn.execute("UPDATE submissions SET status='queued', updated_at=? WHERE submission_id=?",
             (now, target["submission_id"]))
conn.commit()
print(f"已构造接口提报任务 {rpa_id}")
print(f"  商机：{target['target_key']} · opportunity_id={target['opportunity_id']}")
print(f"  商品：{item_ids} → {titles}")
print(f"  作废旧排队任务 {len(stale)} 条")
