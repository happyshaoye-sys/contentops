"""联调：按手填件数提报（验证 counts 参数端到端）。

用法：python tools/submit_with_counts.py 3
给台账里第一个「候选」商机排队提报指定件数，并打印任务与结果。
"""

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

COUNT = int(sys.argv[1]) if len(sys.argv) > 1 else 3
BASE = "http://127.0.0.1:18765"
SHOP = "basichouse_jituan"


def call(path, method="GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
target = connection.execute(
    "SELECT submission_id, target_key, opportunity_id, match_count FROM submissions"
    " WHERE module='opportunity' AND status='candidate' AND opportunity_id<>'' AND match_count>0"
    " ORDER BY updated_at DESC LIMIT 1").fetchone()
if not target:
    print("没有候选商机可选")
    raise SystemExit(1)
print(f"目标商机：{target['target_key']}（opp={target['opportunity_id']}，可提报 {target['match_count']} 件）")
print(f"手填件数：{COUNT}")

status, created = call("/api/submissions/submit", "POST", {
    "module": "opportunity", "shop": SHOP, "limit": 10,
    "keys": [target["target_key"]],
    "counts": {target["submission_id"]: COUNT},
})
print(f"入队：HTTP {status} · {created.get('message') or created.get('error')}")

deadline = time.time() + 120
job = None
while time.time() < deadline:
    time.sleep(3)
    job = connection.execute(
        "SELECT rpa_id, status, payload, result FROM rpa_queue WHERE action='opportunity_api_submit'"
        " ORDER BY created_at DESC LIMIT 1").fetchone()
    if job and job["status"] in ("done", "failed"):
        break
if not job:
    print("没有任务记录")
    raise SystemExit(1)
payload = json.loads(job["payload"] or "{}")
result = json.loads(job["result"] or "{}")
print(f"任务状态={job['status']} 携带商品数={len(payload.get('item_ids') or [])}（应为 {COUNT}）")
print("平台回执：", str(result.get("message"))[:160])
status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
row = next((entry for entry in view.get("rows") or []
            if entry["target_key"] == target["target_key"]), None)
print("台账状态：", (row or {}).get("status"))
