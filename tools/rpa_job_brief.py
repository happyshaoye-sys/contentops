"""紧凑看一条任务：状态 + 关键步骤（不打印整段 payload）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

KEYS = ("图片", "完成", "勾选", "确定", "标题", "正文", "话题", "商品", "发布")


def main():
    rpa_id = sys.argv[1]
    with db.connect() as connection:
        row = connection.execute("SELECT status, action, result, updated_at FROM rpa_queue"
                                 " WHERE rpa_id=?", (rpa_id,)).fetchone()
    if row is None:
        print("没有这条任务")
        return
    data = dict(row)
    print(f"{data['status']}  {data['action']}  {data['updated_at']}")
    try:
        result = json.loads(data["result"] or "{}")
    except ValueError:
        print("回执非 JSON")
        return
    facts = result.get("facts") or {}
    print("state:", result.get("state"), "|", str(result.get("message"))[:160])
    filled = facts.get("filled") or {}
    if filled:
        print("filled.images =", filled.get("images"), "| title:", str(filled.get("title"))[:20])
    for step in facts.get("steps") or []:
        name = str(step.get("name") or "")
        if not any(key in name for key in KEYS):
            continue
        print(("OK " if step.get("ok") else "NO "), name, "||", str(step.get("detail"))[:170])


if __name__ == "__main__":
    main()
