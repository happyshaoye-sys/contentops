"""把「卡在光合发布中」的篇解锁：作废排队/卡住的发布任务 + 状态退回待提交。

用法：python tools/reset_guanghe_queue.py [run_id] [--void-queued]
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796185061-3987267d"
VOID = "--void-queued" in sys.argv

STUCK = json.dumps({"state": "failed", "message": "批量光合发布卡住，人工作废，待重发"},
                   ensure_ascii=False)


def main():
    with db.connect() as connection:
        if VOID:
            rows = connection.execute(
                "SELECT rpa_id, status FROM rpa_queue WHERE action='content_publish'"
                " AND status IN ('queued','claimed')").fetchall()
            for row in rows:
                connection.execute(
                    "UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
                    (STUCK, db.now(), row["rpa_id"]))
            print(f"作废 {len(rows)} 条排队/在跑的发布任务")
        changed = connection.execute(
            "SELECT COUNT(*) AS n FROM buyershow_posts WHERE run_id=?"
            " AND publish='guanghe_publishing'", (RUN,)).fetchone()["n"]
        connection.execute(
            "UPDATE buyershow_posts SET publish='pending', updated_at=?"
            " WHERE run_id=? AND publish='guanghe_publishing'", (db.now(), RUN))
        print(f"解锁 {changed} 篇（光合发布中 → 待提交）")
        stats = {row["publish"]: row["n"] for row in connection.execute(
            "SELECT publish, COUNT(*) AS n FROM buyershow_posts WHERE run_id=? GROUP BY publish",
            (RUN,))}
        print("发布态统计:", stats)


if __name__ == "__main__":
    main()
