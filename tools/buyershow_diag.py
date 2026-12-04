"""排队一次页面诊断。用法：python tools/buyershow_diag.py [url] [seconds]"""

import io
import json
import sqlite3
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

url = sys.argv[1] if len(sys.argv) > 1 else \
    "https://qn.taobao.com/home.htm/content-center/unifiedPublishContent"
seconds = int(sys.argv[2]) if len(sys.argv) > 2 else 25

rpa_id = "diag-" + format(int(time.time()), "x")
now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00")
payload = json.dumps({"module": "content", "shop_id": "basichouse_jituan",
                      "url": url, "seconds": seconds}, ensure_ascii=False)

connection = sqlite3.connect("data/jobs.sqlite3")
connection.execute(
    "INSERT INTO rpa_queue VALUES (?, '', 'basichouse_jituan', 'buyershow_page_diag', ?, 'queued',"
    " NULL, '', '{}', ?, ?)", (rpa_id, payload, now, now))
connection.commit()
connection.close()
print("queued:", rpa_id, "|", url, "|", seconds, "s")

deadline = time.time() + seconds + 120
while time.time() < deadline:
    time.sleep(4)
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                             (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        continue
    print("...", row["status"])
    if row["status"] in ("done", "failed"):
        result = json.loads(row["result"] or "{}")
        print("status:", row["status"])
        print("message:", str(result.get("message"))[:300])
        facts = result.get("facts") or {}
        print("state:", json.dumps(facts.get("state"), ensure_ascii=False)[:400])
        print("\n失败请求:")
        for item in facts.get("failures") or []:
            print(" ", json.dumps(item, ensure_ascii=False)[:220])
        print("\n相关请求:")
        for item in facts.get("requests") or []:
            print(" ", json.dumps(item, ensure_ascii=False)[:200])
        raise SystemExit(0)
print("timeout")
