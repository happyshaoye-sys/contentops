"""看接口返回的台账视图（只应包含最新一批）。"""

import json
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

url = "http://127.0.0.1:18765/api/submissions?module=opportunity&shop=basichouse_jituan"
with urllib.request.urlopen(url, timeout=30) as response:
    data = json.loads(response.read().decode("utf-8"))
rows = data.get("rows") or []
print(f"台账返回 {len(rows)} 条（应为最近一次读取的商机数）")
for row in rows[:12]:
    print(f"  {row['target_key']} · 可提报{row['match_count']} 件 · opp={row['opportunity_id'] or '-'} · {row['status']}")
print("distinct batch:", {row.get("batch_id") for row in rows})
