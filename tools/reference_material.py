"""纯协议挂位测试：直接用 materialId 打 material.reference，不弹层、不点卡片。

用法：
    python tools/reference_material.py <materialId> [business]
    python tools/reference_material.py 3239172222909372
"""
import io
import json
import sqlite3
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

MATERIAL_ID = sys.argv[1] if len(sys.argv) > 1 else ""
BUSINESS = sys.argv[2] if len(sys.argv) > 2 else "pc_sell_detailfirstvideo"
SHOP = "basichouse_jituan"


def main():
    if not MATERIAL_ID.isdigit():
        print("用法：python tools/reference_material.py <materialId 全数字> [business]")
        return 1
    payload = {"module": "content", "shop_id": SHOP,
               "material_id": MATERIAL_ID, "business": BUSINESS}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'reference_material', ?, 'queued', NULL, '', '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print(f"已排队：{rpa_id}｜materialId={MATERIAL_ID}｜business={BUSINESS}")

    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(3)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            print(f"status={row['status']}")
            print(f"message={data.get('message')}")
            print(f"ret={facts.get('ret')}")
            print(f"response={facts.get('response')}")
            for step in facts.get("steps") or []:
                print(f"  {'OK ' if step.get('ok') else '!! '}{step.get('name')}｜{step.get('detail')}")
            return 0 if row["status"] == "done" else 1
        print("...", row["status"])
    print("超时")
    return 1


if __name__ == "__main__":
    sys.exit(main())
