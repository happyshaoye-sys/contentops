"""扫所有标签页/帧找搜推「发视频」抽屉，并打印抓到的字段。

用法：python tools/soutui_scan.py [秒数]
"""

import io
import json
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 60


def main():
    payload = {"module": "content", "shop_id": "basichouse_jituan", "seconds": SECONDS}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_scan', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, "basichouse_jituan", json.dumps(payload, ensure_ascii=False),
             db.now(), db.now()))
    engine.wake()
    print(f"已排队扫描：{rpa_id}｜窗口 {SECONDS} 秒")
    print("请现在点：发布素材 → 发视频（抽屉开着就行）")
    deadline = time.time() + SECONDS + 90
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            print("状态:", row["status"], "|", str(data.get("message"))[:140])
            for step in (data.get("facts") or {}).get("steps") or []:
                print(("OK " if step.get("ok") else "NO "), step.get("name"), "||",
                      str(step.get("detail"))[:400])
            return
    print("超时，用 tools/rpa_steps_all.py 看回执")


if __name__ == "__main__":
    main()
