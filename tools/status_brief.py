"""一句话回答「这条业务到底跑通没」：把最近队列与主图视频相关统计打出来。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row

print("--- 最近 8 条队列 ---")
for row in connection.execute(
        "SELECT action, status, result, updated_at FROM rpa_queue ORDER BY updated_at DESC LIMIT 8"):
    result = json.loads(row["result"] or "{}")
    stamp = str(row["updated_at"] or "")[11:19]
    print(f"{row['action']:20} {row['status']:8} {stamp}  {str(result.get('message'))[:70]}")

print()
print("--- 分类统计 ---")
for action in ("attach_basic_video", "publish_submit", "content_publish", "probe_links"):
    counts = {r["status"]: r["n"] for r in connection.execute(
        "SELECT status, COUNT(*) AS n FROM rpa_queue WHERE action=? GROUP BY status", (action,))}
    print(f"{action:20} {counts}")

print()
print("--- 成功挂到商品位的记录 ---")
for row in connection.execute(
        "SELECT rpa_id, status, result, updated_at FROM rpa_queue"
        " WHERE action='attach_basic_video' AND status='done'"):
    result = json.loads(row["result"] or "{}")
    print(row["rpa_id"][:8], str(row["updated_at"])[11:19], str(result.get("message"))[:90])
