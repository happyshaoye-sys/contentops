"""核对商机提报的真实数量口径（台账状态 vs 今日提交 vs 平台额度）。

用法：python tools/check_submit_counts.py
"""

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row

local = datetime.now(timezone.utc) + timedelta(hours=8)
start = local.replace(hour=0, minute=0, second=0, microsecond=0)
start_iso = (start - timedelta(hours=8)).isoformat(timespec="seconds")
print("今天起点(UTC):", start_iso, "| 现在(北京):", local.strftime("%H:%M"))


def items_of(row):
    try:
        detail = json.loads(row["detail"] or "{}")
    except ValueError:
        return 0
    for key in ("submitted", "item_reported", "count", "items"):
        if isinstance(detail.get(key), (int, float)):
            return int(detail[key])
    return 0


print("\n=== 全量状态分布 ===")
for row in connection.execute(
        "SELECT status, COUNT(*) AS n FROM submissions GROUP BY status ORDER BY n DESC"):
    print(f"  {row['status']:<14} {row['n']:>3} 条")

print("\n=== 今日有更新的台账行 ===")
today = connection.execute(
    "SELECT * FROM submissions WHERE updated_at >= ?", (start_iso,)).fetchall()
print(f"  共 {len(today)} 条")
for row in today[:12]:
    print(f"  {row['updated_at'][11:19]} {str(row['target_key'])[:18]:<18} | {row['status']:<12}"
          f" | 件数 {items_of(row):>3} | 说明 {str(row['detail'] or row['receipt'])[:50]}")

print("\n=== 今日提报任务（rpa_queue） ===")
for row in connection.execute(
        "SELECT action, status, created_at, result FROM rpa_queue"
        " WHERE created_at >= ? AND action LIKE 'opportunity%' ORDER BY created_at DESC LIMIT 8", (start_iso,)):
    result = {}
    try:
        result = json.loads(row["result"] or "{}")
    except ValueError:
        result = {}
    print(f"  {row['created_at'][11:19]} {row['action']:<22} {row['status']:<8} | {str(result.get('message'))[:70]}")
