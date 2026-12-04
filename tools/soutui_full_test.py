"""从干净页面跑一遍搜推发视频（含关联商品），默认只填不发。

用法：
    python tools/soutui_full_test.py            # confirm=false，全链路自检
    python tools/soutui_full_test.py --publish  # 真的点确认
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

PRODUCT = "979734579639"
VIDEO = "data/output/buyershow/bs-1796102540-cd58b43b/video/979734579639-p1-7a8d1s.mp4"
SHOP = "basichouse_jituan"
PUBLISH = "--publish" in sys.argv


def main():
    target = (ROOT / VIDEO).resolve()
    if not target.is_file():
        print("视频不存在：", target)
        return
    with db.connect() as connection:
        row = connection.execute(
            "SELECT title, body FROM buyershow_posts WHERE video_key=? LIMIT 1",
            ("local:" + VIDEO,)).fetchone()
    payload = {"module": "content", "shop_id": SHOP, "product_id": PRODUCT,
               "video_path": str(target),
               "title": str(row["title"] or "")[:20] if row else "",
               "caption": str(row["body"] or "")[:1000] if row else "",
               "confirm": PUBLISH, "reload_first": True,
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_video', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队（confirm=%s）：%s" % (PUBLISH, rpa_id))
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            out = ROOT / "data" / f"_fulltest_{rpa_id[:8]}.txt"
            lines = [f"status={row['status']} state={data.get('state')}",
                     f"message={data.get('message')}",
                     f"uploaded={facts.get('uploaded')} linked={facts.get('linked')}"
                     f" submitted={facts.get('submitted')}",
                     "-" * 50]
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            out.write_text("\n".join(lines), encoding="utf-8")
            print("状态:", row["status"], "|", str(data.get("message"))[:150])
            print("明细写到", out)
            return
    print("超时")


if __name__ == "__main__":
    main()
