"""把卡在 claimed 的队列任务作废（执行端崩溃/卡住时用）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    result = json.dumps({"state": "failed", "message": "执行端卡住，人工作废"}, ensure_ascii=False)
    with db.connect() as connection:
        rows = connection.execute("SELECT rpa_id, action FROM rpa_queue WHERE status='claimed'").fetchall()
        for row in rows:
            connection.execute(
                "UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
                (result, db.now(), row["rpa_id"]))
            print(f"  作废 {row['rpa_id']} {row['action']}")
        print(f"共作废 {len(rows)} 条")


if __name__ == "__main__":
    main()
