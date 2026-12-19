"""图文飞轮 · 坑位快照小样探测：只探几个商品，看扩展读到什么（诊断用）。

用法：
    python tools/flywheel_slots_probe.py                    # 默认探 2 个商品
    python tools/flywheel_slots_probe.py 1101595318882 979734579639
"""

import io
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine, flywheel  # noqa: E402

SHOP = "basichouse_jituan"
DEFAULT_IDS = ["1101595318882", "979734579639"]


def main():
    product_ids = [arg for arg in sys.argv[1:] if arg.isdigit()] or DEFAULT_IDS
    with db.connect() as connection:
        rpa_id = engine.enqueue_flywheel_slots(connection, SHOP, product_ids, flywheel.business_day())
    engine.wake()
    print("已排队：", rpa_id, "| 商品：", ",".join(product_ids))
    deadline = time.time() + 240
    while time.time() < deadline:
        time.sleep(4)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result, updated_at FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] not in ("queued", "claimed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            print("状态:", row["status"], "| 更新:", row["updated_at"])
            print("state:", data.get("state"), "| error_type:", data.get("error_type"))
            print("message:", data.get("message"))
            print("通道:", facts.get("channel"), "| slots 条数:", len(facts.get("slots") or []))
            for row_slot in (facts.get("slots") or [])[:5]:
                print("   ", row_slot)
            print("errors:", (facts.get("errors") or [])[:3])
            for step in (facts.get("steps") or []):
                print("  step:", "OK " if step.get("ok") else "NO ", step.get("name"), "|", step.get("detail"))
            return
        print("  ...", row["status"], time.strftime("%H:%M:%S"))
    print("超时（扩展没领任务？检查扩展是否在线、是否重载过）")


if __name__ == "__main__":
    main()
