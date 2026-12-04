import io
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(r"E:\06-运营\小插件\内容管理看板")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
rpa_id = sys.argv[1]
db = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
db.row_factory = sqlite3.Row
row = db.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
if row is None:
    print("没有这条任务")
    raise SystemExit
data = json.loads(row["result"] or "{}")
lines = [f"状态: {row['status']} | {str(data.get('message'))[:200]}"]
for step in (data.get("facts") or {}).get("steps") or []:
    flag = "OK " if step.get("ok") else "NO "
    lines.append(f"{flag}{step.get('name')}: {str(step.get('detail'))[:220]}")
out = ROOT / "data" / f"_job_{rpa_id[:8]}.txt"
out.write_text("\n".join(lines), encoding="utf-8")
print("wrote", out)
