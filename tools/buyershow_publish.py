"""排队一次种草发布（dry_run 默认开）。用法：python tools/buyershow_publish.py <商品ID> <关键词> [--live]"""

import io
import json
import sqlite3
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

sys.path.insert(0, ".")
from contentops import db, engine  # noqa: E402

product_id = sys.argv[1] if len(sys.argv) > 1 else ""
keyword = sys.argv[2] if len(sys.argv) > 2 else ""
live = "--live" in sys.argv
if not product_id or not keyword:
    print("用法：python tools/buyershow_publish.py <商品ID> <关键词> [--live]")
    raise SystemExit(2)

title = "显高显瘦封神！侧边线条阔腿牛仔裤"
body = ("穿上立刻拥有大长腿的松弛感神裤！\n高腰阔腿版型对身材包容度极高，巧妙修饰假胯宽。\n"
        "侧边利落线条设计拉长腿部比例，视觉显瘦显直。\n垂感十足的面料自带慵懒感，随手搭配基础款短上衣，"
        "轻松穿出随性时髦范！")

with db.connect() as connection:
    rpa_id = engine.enqueue_buyershow_publish(
        connection, "basichouse_jituan", product_id, keyword, title, body,
        topics=["显瘦牛仔裤", "阔腿裤"], count=4, dry_run=not live)
db.wake() if hasattr(db, "wake") else engine.wake()
print("queued:", rpa_id, "|", "live" if live else "dry-run")

deadline = time.time() + 240
while time.time() < deadline:
    time.sleep(4)
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        continue
    print("...", row["status"])
    if row["status"] in ("done", "failed"):
        result = json.loads(row["result"] or "{}")
        print("status:", row["status"])
        print("message:", str(result.get("message") or "")[:300])
        for step in result.get("progress") or []:
            print(f"  [{'ok' if step.get('ok') else '--'}] {step.get('name')}: {str(step.get('detail'))[:150]}")
        facts = result.get("facts") or {}
        for key in ("picked", "published", "dry_run"):
            if key in facts:
                print(f"  {key}: {facts[key]}")
        raise SystemExit(0 if row["status"] == "done" else 1)
print("timeout")
