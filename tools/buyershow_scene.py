"""直接调 scene-plan 验证场景/文案（不建单、不扣点）。

用法：python tools/buyershow_scene.py <run_id 或 oss_key> [count]
"""

import io
import json
import sqlite3
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow_client as bc


def load_settings():
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT key, value FROM settings WHERE key LIKE 'buyershow%'").fetchall()
    connection.close()
    values = {}
    for row in rows:
        try:
            values[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            values[row["key"]] = row["value"]
    return values


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else ""
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 2
    if not target:
        print("用法：python tools/buyershow_scene.py <run_id 或 oss_key> [count]")
        return 2
    values = load_settings()
    token = values.get("buyershow_token")
    origin = (values.get("buyershow_origin") or bc.DEFAULT_ORIGIN).rstrip("/")
    if not token:
        print("没有 token，先跑 tools/buyershow.py token")
        return 1
    key = target
    product_id = "0"
    if not target.startswith("uploads/"):
        connection = sqlite3.connect("data/jobs.sqlite3")
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT product_id, input_oss_key FROM buyershow_items WHERE run_id=? LIMIT 1",
            (target,)).fetchone()
        connection.close()
        if row is None:
            print("找不到这个 run 的输入图")
            return 1
        key, product_id = row["input_oss_key"], row["product_id"]
    plan = bc.scene_plan(origin, token, key, product_id, count, prompts=[], style="product",
                         run_id="probe-scene")
    for index, scene in enumerate(plan["scenes"], 1):
        print(f"--- 场景 {index} ---")
        print("ZH:", scene.get("zh"))
        print("EN:", str(scene.get("en"))[:240])
        print("AXES:", json.dumps(scene.get("axes"), ensure_ascii=False))
    print("\nPRODUCT:", json.dumps(plan.get("product"), ensure_ascii=False)[:200])
    print("source:", plan.get("source"), "| unit_points:", plan.get("unit_points"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
