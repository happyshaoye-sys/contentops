"""对比任务所属店铺与队列店铺，排查「任务一直排队」是不是店铺不匹配。

用法：python tools/shop_check.py
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
print("任务店铺：")
for row in connection.execute(
        "SELECT id, shop_id, status, module FROM tasks WHERE module='content' ORDER BY created_at DESC LIMIT 5"):
    print(f"  {row['id'][:12]} shop={row['shop_id']!r} {row['status']}")
print("队列店铺：")
for row in connection.execute(
        "SELECT action, status, shop_id, payload FROM rpa_queue ORDER BY created_at DESC LIMIT 5"):
    payload = {}
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    print(f"  {row['action']:<18} {row['status']:<8} shop={row['shop_id']!r} payload.shop={payload.get('shop_id')!r}")
print("店铺表：")
columns = [row[1] for row in connection.execute("PRAGMA table_info(shops)")]
label = "shop_name" if "shop_name" in columns else ("title" if "title" in columns else columns[0])
for row in connection.execute(f"SELECT shop_id, {label} FROM shops"):
    print(f"  {row['shop_id']!r} {row[label]}")
