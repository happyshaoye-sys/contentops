"""只读轮询：等批次跑完就退出（全部用 Python，避免 PowerShell 解析 SQL 里的 * ）。"""

import io
import sqlite3
import sys
import time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
ROOT = Path(r"E:\06-运营\小插件\内容管理看板")
DB = ROOT / "data" / "jobs.sqlite3"
RUN = sys.argv[1] if len(sys.argv) > 1 else ""
DEADLINE = time.time() + float(sys.argv[2] if len(sys.argv) > 2 else 2700)


def snapshot():
    connection = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=20)
    connection.row_factory = sqlite3.Row
    try:
        if RUN:
            runs = connection.execute(
                "SELECT run_id, status FROM buyershow_runs WHERE run_id=?", (RUN,)).fetchall()
        else:
            runs = connection.execute(
                "SELECT run_id, status FROM buyershow_runs WHERE status='running'").fetchall()
        detail = {}
        for run in runs:
            rows = connection.execute(
                "SELECT status, COUNT(1) AS n FROM buyershow_posts WHERE run_id=? GROUP BY 1",
                (run["run_id"],)).fetchall()
            detail[run["run_id"]] = {"run": run["status"],
                                     "counts": {row["status"]: row["n"] for row in rows}}
        queue = connection.execute(
            "SELECT COUNT(1) FROM rpa_queue WHERE status IN ('queued','claimed')").fetchone()[0]
        return detail, int(queue)
    finally:
        connection.close()


first = True
while time.time() < DEADLINE:
    detail, queue = snapshot()
    finished = True
    lines = []
    for run_id, info in detail.items():
        counts = info["counts"]
        total = sum(counts.values())
        generated = counts.get("generated", 0)
        live = counts.get("new", 0) + counts.get("submitted", 0) + counts.get("generating", 0)
        failed = counts.get("failed", 0) + counts.get("unconfirmed", 0)
        lines.append(f"{run_id}｜批次={info['run']}｜出图 {generated}/{total}｜在跑 {live}｜失败 {failed}")
        if info["run"] == "running" or live:
            finished = False
    stamp = time.strftime("%H:%M:%S")
    if first:
        print(f"[{stamp}] 开始轮询")
        first = False
    for line in lines:
        print(f"[{stamp}] {line}｜队列 {queue}")
    if finished and queue == 0:
        print(f"[{stamp}] [OK] 已跑完：没有 running 批次、没有在跑的篇、队列为空")
        break
    time.sleep(20)
else:
    print("超时退出（批次可能还在跑）")
