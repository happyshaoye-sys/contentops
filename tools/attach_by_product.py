"""查某个商品的主图视频挂载回执（按商品ID过滤，只读）。

用法：
    python tools/attach_by_product.py <商品ID> [条数]
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

product = sys.argv[1] if len(sys.argv) > 1 else ""
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 5
if not product.isdigit():
    print("用法：python tools/attach_by_product.py <商品ID> [条数]")
    raise SystemExit(1)

conn = sqlite3.connect(str(Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"))
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT rpa_id, status, created_at, updated_at, payload, result FROM rpa_queue "
    "WHERE action IN ('attach_basic_video','itemvideo_sync') AND payload LIKE ? "
    "ORDER BY updated_at DESC LIMIT ?", (f"%{product}%", limit)).fetchall()
conn.close()

print(f"商品 {product} 的回执 {len(rows)} 条")
for row in rows:
    try:
        result = json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        result = {"message": "(回执 JSON 截断)"}
    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    print("=" * 84)
    print(f"{str(row['updated_at'])[:19]}  {row['status']:8}  {row['rpa_id'][:8]}")
    print(f"  msg: {str(result.get('message'))[:220]}")
    print(f"  err: {result.get('error_type')}")
    steps = (result.get("facts") or {}).get("steps") or result.get("progress") or []
    for step in steps:
        print(f"    {'OK ' if step.get('ok') else '!! '}{step.get('name')}｜{str(step.get('detail'))[:130]}")
    facts = result.get("facts") or {}
    for key in ("net_diag", "protocol_save", "save"):
        if facts.get(key):
            print(f"  {key}: {json.dumps(facts[key], ensure_ascii=False)[:300]}")
    print(f"  payload: {json.dumps({k: v for k, v in payload.items() if k != 'video_path'}, ensure_ascii=False)[:220]}")
