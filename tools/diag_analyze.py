import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()

out.write("== 最近 8 条队列 ==\n")
for row in conn.execute("SELECT rpa_id, action, status, claimed_by, created_at, updated_at, result, payload"
                        " FROM rpa_queue ORDER BY created_at DESC LIMIT 8"):
    record = dict(row)
    out.write(f"\n[{record['action']}] {record['status']} by={record['claimed_by']} "
              f"{record['created_at']} -> {record['updated_at']}\n")
    payload = record.get("payload") or "{}"
    out.write(f"  payload: {payload[:400]}\n")
    result = record.get("result") or ""
    out.write(f"  result: {result[:2500]}\n")

out.write("\n== 最近执行日志（rpa 类）==\n")
for row in conn.execute("SELECT created_at, channel, action, status, error_type, detail FROM execution_logs"
                        " WHERE channel='rpa' ORDER BY created_at DESC LIMIT 12"):
    out.write(f"  {row['created_at']} {row['action']} {row['status']} "
              f"{row['error_type']} {str(row['detail'])[:220]}\n")

out.write("\n== 扩展心跳 / 版本 ==\n")
for row in conn.execute("SELECT key, value FROM settings WHERE key LIKE '%version%' OR key LIKE '%rpa%'"
                        " OR key LIKE '%heartbeat%'"):
    out.write(f"  {row['key']} = {str(row['value'])[:200]}\n")

out.write("\n== 候选（商机）==\n")
for row in conn.execute("SELECT target_key, status, labels, match_count, page_index, updated_at"
                        " FROM submissions WHERE module='opportunity' ORDER BY page_index"):
    out.write(f"  [{row['status']}] 标签{row['labels']} 匹配{row['match_count']} idx{row['page_index']} "
              f"{row['target_key']} ({row['updated_at']})\n")

with open(r"data/_shots/diag.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
