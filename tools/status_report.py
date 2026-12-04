import io
import sys
from pathlib import Path

ROOT = Path(r"E:\06-运营\小插件\内容管理看板")
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import sqlite3

db = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
db.row_factory = sqlite3.Row
RUN = "bs-1796185061-3987267d"
lines = ["== 状态分布 =="]
for row in db.execute("SELECT COALESCE(guanghe_work_status,'(空)') AS s, COUNT(*) AS n"
                      " FROM buyershow_posts WHERE run_id=? GROUP BY s", (RUN,)):
    lines.append(f"  {row['s']}: {row['n']}")

lines.append("\n== 按商品 ==")
for row in db.execute(
        "SELECT product_id, guanghe_work_status AS s, COUNT(*) AS n FROM buyershow_posts"
        " WHERE run_id=? GROUP BY product_id, s ORDER BY product_id", (RUN,)):
    lines.append(f"  {row['product_id']}: {row['s']}×{row['n']}")

lines.append("\n== 审核不通过样例（前 8）==")
for row in db.execute(
        "SELECT product_id, idx, title, guanghe_work_id FROM buyershow_posts"
        " WHERE run_id=? AND guanghe_work_status='审核不通过' ORDER BY product_id, idx LIMIT 8",
        (RUN,)):
    lines.append(f"  {row['product_id']}#{row['idx']} {row['guanghe_work_id']} "
                 f"{str(row['title'])[:34]}")

lines.append("\n== 审核通过样例（前 5）==")
for row in db.execute(
        "SELECT product_id, idx, title, guanghe_work_id FROM buyershow_posts"
        " WHERE run_id=? AND guanghe_work_status='审核通过' ORDER BY product_id, idx LIMIT 5",
        (RUN,)):
    lines.append(f"  {row['product_id']}#{row['idx']} {row['guanghe_work_id']} "
                 f"{str(row['title'])[:34]}")

out = ROOT / "data" / "_status_report.txt"
out.write_text("\n".join(lines), encoding="utf-8")
print("wrote", out)
