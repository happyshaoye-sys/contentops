"""看最近一次 attach_basic_video 回执里的 card_pick（含卡片 HTML），判断勾选热区在哪。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT rpa_id, status, result FROM rpa_queue WHERE action='attach_basic_video'"
    " ORDER BY updated_at DESC LIMIT 1").fetchone()
print(row["rpa_id"], row["status"])
result = json.loads(row["result"] or "{}")
facts = result.get("facts") or {}
pick = facts.get("card_pick") or {}
print("card_pick:", json.dumps({k: v for k, v in pick.items() if k != "html"}, ensure_ascii=False))
html = pick.get("html") or ""
print("html len:", len(html))
print(html)
