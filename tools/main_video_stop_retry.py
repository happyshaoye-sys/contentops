"""停止主图视频的「等审核自动回查」：把排队中的等待态就地停下。

背景（2026-12-12）：
    每一轮审核回查都会让执行端自动开标签页去查素材过没过审，
    浏览器会一直自己加载。用户要求关掉自动重试 → 上传完没过审就停在「待挂载」，
    过审后人工点一次发布即可（2 小时内不会重复上传，因为续传标记还留着）。

用法：
    python tools/main_video_stop_retry.py           # 只列出
    python tools/main_video_stop_retry.py --apply   # 真停
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"
APPLY = "--apply" in sys.argv

conn = sqlite3.connect(str(DB), timeout=10)
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT rpa_id, status, payload, result FROM rpa_queue "
    "WHERE action='attach_basic_video' AND status IN ('queued','waiting_review')").fetchall()

print(f"等待中的 attach 任务：{len(rows)} 条")
for row in rows:
    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    print(f"  {row['rpa_id'][:8]}  {row['status']:14} 商品={payload.get('product_id')}"
          f"  下次检查={payload.get('next_review_at') or '-'}")

if not APPLY:
    print("\n（只列表，没改动。加 --apply 才真停）")
    raise SystemExit(0)

stopped = 0
for row in rows:
    try:
        payload = json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    payload.pop("next_review_at", None)
    result = {"state": "pending_attach", "error_type": "attach_review_waiting",
              "message": "素材还在千牛审核，过审后重新点一次发布即可挂载（已关闭自动回查）"}
    stopped += conn.execute(
        "UPDATE rpa_queue SET status='done', payload=?, result=? "
        "WHERE rpa_id=? AND status IN ('queued','waiting_review')",
        (json.dumps(payload, ensure_ascii=False), json.dumps(result, ensure_ascii=False),
         row["rpa_id"])).rowcount

conn.commit()
left = conn.execute(
    "SELECT COUNT(*) FROM rpa_queue WHERE action='attach_basic_video' "
    "AND status IN ('queued','waiting_review')").fetchone()[0]
conn.close()
print(f"\n已停 {stopped} 条；剩余等待中的 attach 任务：{left}")
print("现在不会再自动开标签页了。要挂就人工点一次发布。")
