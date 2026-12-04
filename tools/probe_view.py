"""看某个探针回执的 links / bodySample（找真实入口用）。用法：python tools/probe_view.py [行数]"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT status, updated_at, result FROM rpa_queue WHERE action='probe_links' "
    "ORDER BY updated_at DESC LIMIT 1").fetchone()
connection.close()
if row is None:
    print("没有 probe_links 记录")
    raise SystemExit(0)
result = json.loads(row["result"] or "{}")
facts = result.get("facts") or {}
print(f"{row['status']} {str(row['updated_at'])[:19]}  {facts.get('url')}")
print("title:", facts.get("title"))
print("\n=== links（含 content/创作 的） ===")
for link in facts.get("links") or []:
    combined = f"{link.get('text')} {link.get('href')}"
    if any(key in combined for key in ("content", "创作", "统一", "publish")):
        print(" ", link.get("text"), "→", link.get("href"))
print("\n=== clickable（含 创作/内容 的） ===")
for item in facts.get("clickable") or []:
    if any(key in str(item.get("text")) for key in ("创作", "内容", "统一")):
        print(" ", json.dumps(item, ensure_ascii=False))
print("\n=== bodySample ===")
print(str(facts.get("bodySample") or "")[:600])
