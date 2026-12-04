"""清场：放掉残留的「离开此网站？」弹窗、拆 beforeunload、关掉残留的光合/编辑器标签页。

用法：python tools/editor_reset.py
"""

import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SHOP = "basichouse_jituan"


def main():
    payload = {"module": "content", "shop_id": SHOP}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'editor_reset', ?, 'queued', NULL, '', '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队清场：", rpa_id)
    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(3)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            print("状态:", row["status"], "|", str(data.get("message"))[:160])
            for step in (data.get("facts") or {}).get("steps") or []:
                print(("OK " if step.get("ok") else "NO "), step.get("name"), "||",
                      str(step.get("detail"))[:400])
            return
    print("超时")


if __name__ == "__main__":
    main()
