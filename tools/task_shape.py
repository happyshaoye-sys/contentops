"""看任务详情 API 的字段类型，确认前端模板里的 product_ids/tags 是数组还是字符串。"""

import json
import sqlite3
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

conn = sqlite3.connect(r"data/jobs.sqlite3")
row = conn.execute("SELECT id FROM tasks WHERE module='content' ORDER BY created_at DESC LIMIT 1").fetchone()
conn.close()
if not row:
    print("没有 content 任务")
    raise SystemExit(0)
task_id = row[0]
print("task id:", task_id)
with urllib.request.urlopen(f"http://127.0.0.1:18765/api/tasks/{task_id}", timeout=20) as response:
    data = json.loads(response.read().decode("utf-8"))
task = data.get("task") or data
for key in ("title", "caption", "tags", "product_ids", "variant_config", "module", "position_type", "status"):
    value = task.get(key)
    print(f"  {key}: {type(value).__name__} = {str(value)[:70]}")
print("顶层键:", sorted(data.keys())[:12])
