"""验证「后台 fetch 采集」是否真的不开窗就能落主图。

用法：python tools/collect_via_fetch.py [商品ID]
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

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "1090506359491"
SHOP = "basichouse_jituan"


def main():
    with db.connect() as connection:
        rpa_id, error = engine.enqueue_collect_materials(connection, PRODUCT, SHOP)
    if not rpa_id:
        print("排队失败：", error)
        return
    engine.wake()
    print("已排队采集：", rpa_id)
    deadline = time.time() + 240
    while time.time() < deadline:
        time.sleep(4)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            print("状态:", row["status"], "|", str(data.get("message"))[:160])
            print("via:", facts.get("via"), "| 主图:", facts.get("main_count"),
                  "| 详情图:", facts.get("detail_count"), "| 解析到:", facts.get("parsed"))
            return
    print("超时")


if __name__ == "__main__":
    main()
