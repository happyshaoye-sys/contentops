"""当前商机链路状态快照（只读，不改数据）。"""

import glob
import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

out.write("== 最近队列 ==\n")
for row in conn.execute("SELECT action, status, claimed_by, created_at, updated_at, result"
                        " FROM rpa_queue ORDER BY created_at DESC LIMIT 6"):
    out.write(f"{row['action']:24s} {row['status']:8s} {(row['claimed_by'] or '-'):10s} "
              f"{row['created_at']} -> {row['updated_at']}\n")
    if row["status"] in ("failed", "done"):
        try:
            payload = json.loads(row["result"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        message = str(payload.get("message") or "")
        if message:
            out.write(f"    {message[:400]}\n")

out.write("\n== 商机台账（有商品的）==\n")
total = conn.execute("SELECT COUNT(*) FROM submissions WHERE module='opportunity'").fetchone()[0]
matched = conn.execute("SELECT COUNT(*) FROM submissions WHERE module='opportunity' AND match_count>0").fetchone()[0]
for row in conn.execute("SELECT target_key, match_count, status, detail FROM submissions"
                        " WHERE module='opportunity' AND match_count>0"
                        " ORDER BY match_count DESC, updated_at DESC LIMIT 12"):
    try:
        detail = json.loads(row["detail"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    out.write(f"  {row['target_key']}: {row['match_count']} 件 [{row['status']}] "
              f"{str(detail.get('message') or '')[:80]}\n")
out.write(f"  合计候选 {total} 条，其中有商品 {matched} 条\n")

out.write("\n== 取证文件 ==\n")
for path in sorted(glob.glob(r"data/_shots/panel-probe-*.json"))[-3:]:
    out.write(f"  {path}\n")

with open(r"data/_shots/now.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
