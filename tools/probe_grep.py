"""在最近的探针回执里搜关键词，看抽屉/上传入口到底有没有被抓到。"""

import json
import sqlite3
import sys

KEYS = ["本地上传", "该商品素材", "上传文件", "素材详情", "商品视频", "上传", "发布", "iframe"]

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT rpa_id, result, updated_at FROM rpa_queue WHERE action='probe_links'"
    " ORDER BY updated_at DESC LIMIT 1").fetchone()
text = row["result"] or ""
print("rpa_id:", row["rpa_id"], "bytes:", len(text))
for key in KEYS:
    print(f"  {key}: {text.count(key)}")
facts = json.loads(text).get("facts") or {}
print("logs keys:", list(facts.keys()))
print("shot:", facts.get("shot"))
print("frames:", len(facts.get("frames") or []))
print("bodySample tail:", (facts.get("bodySample") or "")[-500:])
if len(sys.argv) > 1 and sys.argv[1] == "--dump":
    print(json.dumps(facts, ensure_ascii=False, indent=1)[:6000])
