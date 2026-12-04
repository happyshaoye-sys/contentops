"""看商机提报任务的真实执行情况（只读）。"""

import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

out.write("== opportunity_submit 队列 ==\n")
rows = list(conn.execute("SELECT rpa_id, status, claimed_by, created_at, updated_at, payload, result"
                         " FROM rpa_queue WHERE action='opportunity_submit'"
                         " ORDER BY created_at DESC LIMIT 8"))
if not rows:
    out.write("  没有提报任务\n")
for row in rows:
    out.write(f"\n[{row['status']}] claimed_by={row['claimed_by'] or '-'} "
              f"{row['created_at']} -> {row['updated_at']}\n")
    try:
        payload = json.loads(row["payload"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    out.write(f"  target={payload.get('target_key')} limit={payload.get('limit')} "
              f"titles={len(payload.get('product_titles') or [])} 个\n")
    result = row["result"] or ""
    if result and result != "{}":
        out.write(f"  result: {result[:700]}\n")

out.write("\n== 台账里排队/提报中的商机 ==\n")
for row in conn.execute("SELECT target_key, status, match_count, updated_at, detail FROM submissions"
                        " WHERE module='opportunity' AND status IN ('queued','submitting','needs_review','failed')"
                        " ORDER BY updated_at DESC LIMIT 8"):
    try:
        detail = json.loads(row["detail"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    out.write(f"  [{row['status']}] {row['target_key']} 匹配{row['match_count']} {row['updated_at']}\n")
    out.write(f"      {str(detail.get('message') or '')[:200]}\n")

out.write("\n== 最近执行日志（rpa）==\n")
for row in conn.execute("SELECT created_at, action, status, error_type, detail FROM execution_logs"
                        " WHERE channel='rpa' ORDER BY created_at DESC LIMIT 10"):
    out.write(f"  {row['created_at']} {row['action']} {row['status']} {row['error_type'] or ''}\n")
    out.write(f"      {str(row['detail'] or '')[:220]}\n")

with open(r"data/_shots/submit_state.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
