"""打印最近探针回执里的 rightSide（右侧抽屉里 cursor:pointer 的槽位卡片）。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT result FROM rpa_queue WHERE action='probe_links' ORDER BY updated_at DESC LIMIT 1").fetchone()
facts = json.loads(row["result"]).get("facts") or {}
right = facts.get("rightSide") or []
print("rightSide:", len(right), "viewport:", facts.get("viewport"))
for item in right:
    print(f"  [{item['x']},{item['y']}] {item['w']}x{item['h']} {item['tag']} {item['cls']} {item['text']!r}")
