"""搜推批量发布进度：队列状态 + 每篇 soutui_status + 最近几条回执。

用法：python tools/soutui_status.py [run_id]
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796185061-3987267d"


def main():
    with db.connect() as connection:
        states = {}
        for row in connection.execute(
                "SELECT status, COUNT(*) AS n FROM rpa_queue WHERE action IN"
                " ('soutui_image','soutui_video') GROUP BY status"):
            states[str(row["status"])] = int(row["n"])
        posts = {}
        for row in connection.execute(
                "SELECT soutui_status, COUNT(*) AS n FROM buyershow_posts WHERE run_id=?"
                " GROUP BY soutui_status", (RUN,)):
            posts[str(row["soutui_status"] or "未发")] = int(row["n"])
        recent = connection.execute(
            "SELECT rpa_id, action, status, payload, result, created_at FROM rpa_queue"
            " WHERE action IN ('soutui_image','soutui_video')"
            " ORDER BY created_at DESC LIMIT 6").fetchall()
    print("队列：", " / ".join(f"{key}={value}" for key, value in sorted(states.items())))
    print("本篇状态：", " / ".join(f"{key}={value}" for key, value in sorted(posts.items())))
    print("-" * 70)
    for row in recent:
        try:
            payload = json.loads(row["payload"] or "{}")
        except ValueError:
            payload = {}
        ref = payload.get("buyershow") or {}
        data = json.loads(row["result"] or "{}")
        label = f"{ref.get('product_id', '?')}#{ref.get('idx', '?')}"
        print(f"{row['created_at'][11:19]} {label:<22} {row['status']:<8}"
              f" {str(data.get('message') or data.get('state') or '')[:80]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
