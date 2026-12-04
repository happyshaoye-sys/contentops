"""对比主帧 dump 与「点开后立刻抓」的 frames dump，看抽屉里的槽位卡片在哪一份里。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT result FROM rpa_queue WHERE action='probe_links' ORDER BY updated_at DESC LIMIT 1").fetchone()
facts = json.loads(row["result"]).get("facts") or {}

print("shot:", facts.get("shot"))
print("drawer in main body:", "该商品素材" in (facts.get("bodySample") or ""))

frames = facts.get("frames") or []
for frame in frames:
    print(f"frame {frame.get('frameId')} hits={len(frame.get('hits') or [])} right={len(frame.get('rightSide') or [])}")
    print("   drawer in frame body:", "该商品素材" in (frame.get("body") or ""))
    for item in (frame.get("rightSide") or []):
        if item["y"] > 300:
            print(f"   [{item['x']},{item['y']}] {item['w']}x{item['h']} {item['tag']} {item['cls']} {item['text']!r}")

print("main rightSide (y>300, x>2100):")
for item in (facts.get("rightSide") or []):
    if item["y"] > 300 and item["x"] > 2100:
        print(f"   [{item['x']},{item['y']}] {item['w']}x{item['h']} {item['tag']} {item['cls']} {item['text']!r}")
