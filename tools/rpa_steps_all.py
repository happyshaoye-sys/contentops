"""打印某条 RPA 任务的全部步骤（不过滤）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RPA = sys.argv[1]


def main():
    with db.connect() as connection:
        row = connection.execute("SELECT status, action, result FROM rpa_queue WHERE rpa_id=?",
                                 (RPA,)).fetchone()
    if row is None:
        print("没有这条任务")
        return
    data = json.loads(row["result"] or "{}")
    print("status:", row["status"], "| action:", row["action"], "| state:", data.get("state"))
    print("message:", str(data.get("message"))[:300])
    for step in (data.get("facts") or {}).get("steps") or []:
        print(("OK " if step.get("ok") else "NO "), step.get("name"), "||",
              str(step.get("detail"))[:320])


if __name__ == "__main__":
    main()
