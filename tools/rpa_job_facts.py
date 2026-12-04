"""导出某条 RPA 任务的 facts（结构化回执），可选只挑某些 key。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    rpa_id = sys.argv[1]
    keys = sys.argv[2].split(",") if len(sys.argv) > 2 else []
    with db.connect() as connection:
        row = connection.execute("SELECT result FROM rpa_queue WHERE rpa_id=?",
                                 (rpa_id,)).fetchone()
    if row is None:
        print("没有这条任务")
        return
    try:
        result = json.loads(row["result"] or "{}")
    except ValueError:
        print("回执不是合法 JSON：", (row["result"] or "")[:400])
        return
    print("message:", result.get("message"))
    facts = result.get("facts") or {}
    for key, value in facts.items():
        if keys and key not in keys:
            continue
        print(f"--- {key} ---")
        if isinstance(value, list):
            for item in value[:80]:
                print("  ", json.dumps(item, ensure_ascii=False)[:300])
        else:
            print("  ", json.dumps(value, ensure_ascii=False)[:1500])


if __name__ == "__main__":
    main()
