"""诊断：最近几次提报任务走的是接口通道还是页面通道，以及失败原因。"""

import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

out.write("== 最近 8 条提报任务 ==\n")
for row in conn.execute(
        "SELECT created_at, action, status, claimed_by, payload, result FROM rpa_queue"
        " WHERE action IN ('opportunity_submit','opportunity_api_submit')"
        " ORDER BY created_at DESC LIMIT 8"):
    try:
        payload = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    try:
        result = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        result = {}
    out.write(f"\n{row['created_at']} {row['action']:26s} {row['status']:8s}\n")
    out.write(f"  target={payload.get('target_key')} opportunity_id={payload.get('opportunity_id') or '(空)'} "
              f"item_ids={len(payload.get('item_ids') or [])} titles={len(payload.get('product_titles') or [])} limit={payload.get('limit')}\n")
    out.write(f"  → {str(result.get('message'))[:120]}\n")

out.write("\n== 台账里这些商机的明细 ==\n")
for key in ("白鸭绒短款排骨羽绒服", "复古灯芯绒羽绒外套"):
    row = conn.execute("SELECT target_key, status, match_count, opportunity_id, matched_items, batch_id"
                       " FROM submissions WHERE target_key=? ORDER BY updated_at DESC LIMIT 1", (key,)).fetchone()
    if not row:
        continue
    try:
        items = json.loads(row["matched_items"] or "[]")
    except (TypeError, ValueError):
        items = []
    with_id = [item for item in items if str(item.get("id") or "")]
    pending = [item for item in items if not item.get("reported")]
    out.write(f"  {row['target_key']}: status={row['status']} match_count={row['match_count']} "
              f"opp={row['opportunity_id'] or '(空)'} batch={row['batch_id']}\n")
    out.write(f"    明细 {len(items)} 条，其中有 id 的 {len(with_id)} 条，未提报 {len(pending)} 条\n")
    if items:
        out.write(f"    样例：{json.dumps(items[0], ensure_ascii=False)[:160]}\n")

with open(r"data/_shots/submit_diag.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
