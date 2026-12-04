"""列最近 RPA 队列任务（按创建时间倒序）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 15
ONLY = sys.argv[2] if len(sys.argv) > 2 else ""


def main():
    with db.connect() as connection:
        rows = connection.execute(
            "SELECT rpa_id, action, status, shop_id, claimed_by, payload, result, created_at"
            " FROM rpa_queue ORDER BY created_at DESC LIMIT ?", (LIMIT,)).fetchall()
        for row in rows:
            data = dict(row)
            if ONLY and data["action"] != ONLY:
                continue
            payload = json.loads(data["payload"] or "{}")
            result = data.get("result") or ""
            try:
                result = json.loads(result) if result else {}
            except ValueError:
                result = {"raw": result[:120]}
            print(f"{data['created_at'][11:19]} {data['action']:<26} {data['status']:<8}"
                  f" by={data['claimed_by'] or '-':<10} kw={payload.get('keyword') or '-'}"
                  f" msg={str(result.get('message') or '')[:60]}")


if __name__ == "__main__":
    main()
