"""真发一条：复用已经填好的搜推发视频抽屉，直接点「确认」。

用法：python tools/soutui_publish_now.py [product_id]
"""

import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "979734579639"
VIDEO = "data/output/buyershow/bs-1796102540-cd58b43b/video/979734579639-p1-7a8d1s.mp4"
SHOP = "basichouse_jituan"


def main():
    target = (ROOT / VIDEO).resolve()
    if not target.is_file():
        print("视频不存在：", target)
        return
    with db.connect() as connection:
        row = connection.execute(
            "SELECT title, body FROM buyershow_posts WHERE video_key=? LIMIT 1",
            ("local:" + VIDEO,)).fetchone()
    title = str(row["title"] or "")[:20] if row else ""
    caption = str(row["body"] or "")[:1000] if row else ""
    payload = {"module": "content", "shop_id": SHOP, "product_id": PRODUCT,
               "video_path": str(target), "title": title, "caption": caption,
               "confirm": True, "skip_link": True, "force_confirm": True,
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_video', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队发布：", rpa_id)
    print("标题：", title)
    deadline = time.time() + 420
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            out = ROOT / "data" / f"_publish_{rpa_id[:8]}.txt"
            lines = [f"status={row['status']} state={data.get('state')}",
                     f"message={data.get('message')}",
                     f"uploaded={facts.get('uploaded')} submitted={facts.get('submitted')}"
                     f" linked={facts.get('linked')}",
                     "-" * 50]
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            out.write_text("\n".join(lines), encoding="utf-8")
            print("状态:", row["status"], "|", str(data.get("message"))[:160])
            print("明细写到", out)
            return
    print("超时，用 tools/soutui_watch.py 看")


if __name__ == "__main__":
    main()
