"""回填 submissions.submitted_at / item_count（老数据没有这两列时的迁移）。

用法：
  python tools/backfill_submitted.py         # 只看会改多少行
  python tools/backfill_submitted.py --fix    # 执行回填

submitted_at 取 updated_at（老记录没有更精确的提交时间）；
item_count 尽量从提报任务回执里解析「接口提报成功：N 个商品」。
"""

import json
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
fix = "--fix" in sys.argv
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row

targets = connection.execute(
    "SELECT submission_id, target_key, status, updated_at, detail FROM submissions"
    " WHERE submitted_at='' AND status IN ('submitted','approved','rejected','submitting')").fetchall()
print(f"需要回填 submitted_at 的行：{len(targets)}")

# 用提报任务回执反推件数：{target_label 片段: 件数}
items = {}
for row in connection.execute(
        "SELECT result FROM rpa_queue WHERE action LIKE 'opportunity_api_submit%' AND status='done'"):
    try:
        result = json.loads(row["result"] or "{}")
    except ValueError:
        continue
    message = str(result.get("message") or "")
    match = re.search(r"提报成功：(\d+) 个商品.*?商机\s*(.+?)(?:（|$)", message)
    if match:
        items[match.group(2).strip()] = int(match.group(1))
print(f"从任务回执解析到 {len(items)} 个商机的件数")

filled = 0
for row in targets:
    label = str(row["target_key"])
    count = 0
    for name, value in items.items():
        if name and (name in label or label in name):
            count = value
            break
    if fix:
        connection.execute(
            "UPDATE submissions SET submitted_at=?, item_count=? WHERE submission_id=?",
            (row["updated_at"] or "", count, row["submission_id"]))
        filled += 1
    else:
        print(f"  {label[:24]:<24} {row['status']:<10} → submitted_at={row['updated_at'][:19]} item_count={count}")

if fix:
    connection.commit()
    print(f"已回填 {filled} 行")
    left = connection.execute(
        "SELECT COUNT(*) FROM submissions WHERE submitted_at=''"
        " AND status IN ('submitted','approved','rejected','submitting')").fetchone()[0]
    print("仍未回填：", left)
