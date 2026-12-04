"""把最近一次 读取清单 / 页面取证 的完整落库 JSON 拆出来看（只读）。"""

import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

for action in ("opportunity_discover", "opportunity_probe"):
    row = conn.execute("SELECT created_at, result FROM rpa_queue WHERE action=? ORDER BY created_at DESC LIMIT 1",
                       (action,)).fetchone()
    out.write(f"===== {action} @ {row['created_at'] if row else '-'} =====\n")
    if not row:
        continue
    try:
        payload = json.loads(row["result"] or "{}")
    except (TypeError, ValueError) as error:
        out.write(f"  解析失败：{error}\n")
        continue
    out.write(f"message: {payload.get('message')}\n")
    facts = payload.get("facts") or {}
    out.write(f"facts keys: {sorted(facts.keys())}\n")
    for key in ("pages", "panels", "stopped", "read_products", "panel_why", "clickMode", "new_tab_mode"):
        if key in facts:
            out.write(f"  {key} = {str(facts.get(key))[:300]}\n")
    items = facts.get("items") or []
    out.write(f"items: {len(items)}\n")
    for item in items[:4]:
        out.write(f"  - {item.get('key')} page={item.get('page')} count={item.get('panel_count')} "
                  f"items={len(item.get('panel_items') or [])}\n")
        out.write(f"      issue={item.get('panel_issue')}\n")
        if item.get("panel_why"):
            out.write(f"      why={str(item.get('panel_why'))[:600]}\n")
        if item.get("panel_url"):
            out.write(f"      panel_url={item.get('panel_url')}\n")
    if action == "opportunity_probe":
        for side in ("before", "after"):
            data = facts.get(side) or {}
            out.write(f"  [{side}] url={data.get('url')} checkboxes={data.get('checkboxes')} "
                      f"batch={data.get('batchNodes')}\n")
            out.write(f"      productInputs={data.get('productInputs')}\n")
            out.write(f"      overlays={data.get('overlays')}\n")
            out.write(f"      frames={data.get('frames')}\n")
            out.write(f"      bodyText={str(data.get('bodyText'))[:300]}\n")
        out.write(f"  tabs={facts.get('tabs')}\n")
        out.write(f"  clickTarget={facts.get('clickTarget')}\n")
    out.write("\n")

with open(r"data/_shots/detail.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
