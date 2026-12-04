import io
import sqlite3

c = sqlite3.connect(r"data/jobs.sqlite3")
c.row_factory = sqlite3.Row
out = io.StringIO()
out.write("商机候选（shop=basichouse_jituan）：\n")
for row in c.execute("SELECT target_key, target_label, status, labels, match_count, page_index FROM submissions"
                     " WHERE module='opportunity' ORDER BY page_index"):
    out.write(f"  [{row['status']}] 标签{row['labels']} 匹配{row['match_count']} idx{row['page_index']} "
              f"{row['target_key']} | {row['target_label']}\n")
with open(r"data/_shots/submissions.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
