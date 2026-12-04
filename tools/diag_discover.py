import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

out.write("== 最近 3 条 opportunity_discover ==\n")
for row in conn.execute(
        "SELECT status, created_at, updated_at, result FROM rpa_queue"
        " WHERE action='opportunity_discover' ORDER BY created_at DESC LIMIT 3"):
    record = dict(row)
    out.write(f"\n[{record['status']}] {record['created_at']} -> {record['updated_at']}\n")
    try:
        payload = json.loads(record["result"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    out.write(f"  message: {payload.get('message')}\n")
    facts = payload.get("facts") or {}
    items = facts.get("items") or []
    out.write(f"  pages={facts.get('pages')} panels={facts.get('panels')} "
              f"stopped={facts.get('stopped')} panel_why={facts.get('panel_why')}\n")
    out.write(f"  items={len(items)}，有 panel_items 的={sum(1 for i in items if i.get('panel_items') is not None)}\n")
    for item in items[:4]:
        out.write(f"    - {item.get('key')} page={item.get('page')} "
                  f"panel_items={len(item.get('panel_items') or [])} issue={item.get('panel_issue')}\n")

with open(r"data/_shots/discover_diag.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
