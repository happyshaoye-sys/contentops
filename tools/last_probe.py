"""打印最近几次内容中心取证任务的回执与关键事实（排查用）。"""

import json
import sqlite3
import sys

action = sys.argv[1] if len(sys.argv) > 1 else "content_probe"
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 2

connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, status, result, updated_at FROM rpa_queue WHERE action=? ORDER BY updated_at DESC LIMIT ?",
    (action, limit)).fetchall()
for row in rows:
    result = json.loads(row["result"] or "{}")
    print(f"[{row['updated_at']}] {row['status']}")
    print("  msg:", str(result.get("message"))[:400])
    facts = result.get("facts") or {}
    for key in ("editor_ready", "editor_how", "form", "url", "editorUrl", "bodySample"):
        if key in facts:
            print(f"  {key}:", str(facts[key])[:220])
    if facts.get("shots"):
        print("  shots:", facts["shots"])
    if facts.get("editor_state"):
        print("  state:", json.dumps(facts["editor_state"], ensure_ascii=False)[:300])
    sections = [item["keyword"] for item in (facts.get("sections") or []) if item.get("found")]
    if sections:
        print("  top hits:", "、".join(sections))
    bottom = facts.get("bottom") or {}
    bottom_hits = [item["keyword"] for item in (bottom.get("sections") or []) if item.get("found")]
    if bottom_hits:
        print("  bottom hits:", "、".join(bottom_hits))
    if facts.get("inputs"):
        print("  inputs:", len(facts["inputs"]))
        for item in facts["inputs"][:14]:
            print("    ", item.get("tag"), item.get("type"), repr(item.get("placeholder"))[:26],
                  repr(item.get("className"))[:40], "max=", item.get("maxLength"), "vis=", item.get("visible"),
                  item.get("pos"))
    if bottom.get("inputs"):
        print("  bottom inputs:", len(bottom["inputs"]))
        for item in bottom["inputs"][:14]:
            print("    ", item.get("tag"), item.get("type"), repr(item.get("placeholder"))[:26],
                  repr(item.get("className"))[:40], "vis=", item.get("visible"), item.get("pos"))
    print()
