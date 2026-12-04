"""看一条 RPA 队列任务的载荷（排查派单内容用）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    rpa_id = sys.argv[1]
    with db.connect() as connection:
        row = connection.execute(
            "SELECT rpa_id, task_id, action, status, shop_id, claimed_by, payload, result,"
            " created_at, updated_at FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        if row is None:
            print("没有这条任务")
            return
        data = dict(row)
        print(f"action={data['action']} status={data['status']} shop={data['shop_id']}"
              f" claimed_by={data['claimed_by']} updated={data['updated_at']}")
        print("payload:", json.dumps(json.loads(data["payload"] or "{}"),
                                     ensure_ascii=False, indent=2)[:2000])
        if data.get("result"):
            print("result:", str(data["result"])[:800])


if __name__ == "__main__":
    main()
