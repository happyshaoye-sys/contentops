import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

row = conn.execute(
    "SELECT status, created_at, updated_at, payload, result FROM rpa_queue"
    " WHERE action='opportunity_discover' ORDER BY created_at DESC LIMIT 1").fetchone()
out.write("== 最近一次读取清单 ==\n")
if row:
    out.write(f"status={row['status']} {row['created_at']} -> {row['updated_at']}\n")
    out.write(f"payload={row['payload']}\n")
    try:
        payload = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    out.write(f"message={payload.get('message')}\n")
    facts = payload.get("facts") or {}
    out.write(f"pages={facts.get('pages')} panels={facts.get('panels')} "
              f"stopped={facts.get('stopped')} read_products={facts.get('read_products')}\n")
    out.write(f"panel_why={facts.get('panel_why')}\n")
    items = facts.get("items") or []
    out.write(f"\nitems={len(items)}\n")
    for item in items[:6]:
        out.write(f"  - {item.get('key')} page={item.get('page')} "
                  f"panel_count={item.get('panel_count')} "
                  f"panel_items={len(item.get('panel_items') or [])}\n")
        if item.get("panel_issue"):
            out.write(f"      issue: {item.get('panel_issue')}\n")
        if item.get("panel_why"):
            out.write(f"      why: {item.get('panel_why')}\n")
else:
    out.write("没有记录\n")

out.write("\n== 台账里最近写入的说明 ==\n")
for item in conn.execute(
        "SELECT target_key, status, match_count, updated_at, detail FROM submissions"
        " WHERE module='opportunity' ORDER BY updated_at DESC LIMIT 4"):
    try:
        detail = json.loads(item["detail"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    out.write(f"  [{item['status']}] 匹配{item['match_count']} {item['target_key']} "
              f"({item['updated_at']})\n      {detail.get('message')}\n")

with open(r"data/_shots/panel_diag.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
