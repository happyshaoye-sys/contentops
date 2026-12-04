"""起一次搜推素材抽屉快照：窗口期内请手工点「发布素材 → 发视频」。"""

import io
import json
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 75


def main():
    payload = {"module": "content", "shop_id": "basichouse_jituan", "seconds": SECONDS,
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_inspect', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, "basichouse_jituan", json.dumps(payload, ensure_ascii=False),
             db.now(), db.now()))
    engine.wake()
    print(f"已排队快照：{rpa_id}｜窗口 {SECONDS} 秒")
    print("请现在手工点：发布素材 → 发视频（抽屉打开就行，不用填）")
    deadline = time.time() + SECONDS + 90
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            snap = (data.get("facts") or {}).get("snapshot") or {}
            print("状态:", row["status"], "|", str(data.get("message"))[:120])
            print("drawerText:", str(snap.get("drawerText"))[:400])
            print("inputs:", json.dumps(snap.get("inputs"), ensure_ascii=False)[:600])
            print("textareas:", json.dumps(snap.get("textareas"), ensure_ascii=False)[:300])
            print("buttons:", json.dumps(snap.get("buttons"), ensure_ascii=False)[:400])
            print("files:", json.dumps(snap.get("files"), ensure_ascii=False)[:200])
            print("uploadHints:", json.dumps(snap.get("uploadHints"), ensure_ascii=False)[:300])
            return
    print("超时了，用 tools/rpa_steps_all.py 看回执")


if __name__ == "__main__":
    main()
