"""只读回查：确认某个关键词在图片空间里有几个文件（不上传、不扣点）。

用法：python tools/buyershow_space_verify.py 种草8d8f4dp1
"""

import io
import json
import sqlite3
import sys
import time
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"
DB = "data/jobs.sqlite3"


def post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def main():
    keyword = sys.argv[1] if len(sys.argv) > 1 else ""
    if not keyword:
        print("用法：python tools/buyershow_space_verify.py <关键词>")
        return 2
    # 直接复用队列动作：verify_only 模式下 url/name 只用于期望数量
    with sqlite3.connect(DB) as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_space_upload', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            ("verify-" + format(int(time.time()), "x"), "basichouse_jituan",
             json.dumps({"module": "content", "shop_id": "basichouse_jituan", "keyword": keyword,
                         "urls": ["x"] * 4, "names": [], "verify_only": True},
                        ensure_ascii=False),
             time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), time.strftime("%Y-%m-%dT%H:%M:%S+00:00")))
        rpa_id = "verify-" + format(int(time.time()), "x")
    print("queued:", rpa_id, "| 只读回查", keyword)
    deadline = time.time() + 150
    while time.time() < deadline:
        time.sleep(4)
        with sqlite3.connect(DB) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row is None:
            continue
        print("...", row["status"])
        if row["status"] in ("done", "failed"):
            result = json.loads(row["result"] or "{}")
            print("status:", row["status"])
            print("message:", str(result.get("message") or "")[:300])
            facts = result.get("facts") or {}
            print("verify:", json.dumps(facts.get("verify"), ensure_ascii=False)[:400])
            print("steps:", json.dumps(result.get("progress") or [], ensure_ascii=False)[:300])
            return 0 if row["status"] == "done" else 1
    print("timeout")
    return 1


if __name__ == "__main__":
    sys.exit(main())
