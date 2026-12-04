"""打印最近一次 attach_basic_video 的 structure（弹层里的卡片/勾选控件结构）。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT result FROM rpa_queue WHERE action='attach_basic_video'"
    " ORDER BY updated_at DESC LIMIT 1").fetchone()
facts = json.loads(row["result"] or "{}").get("facts") or {}
print("card_pick:", json.dumps(facts.get("card_pick") or {}, ensure_ascii=False)[:400])
for frame in facts.get("structure") or []:
    nodes = frame.get("nodes") or []
    if not nodes:
        continue
    print(f"== frame {frame.get('frameId')}  nodes={len(nodes)}")
    for node in nodes:
        print(f"   [{node['x']},{node['y']}] {node['w']}x{node['h']} {node['tag']} {node['cls']} {node['text']!r}")
