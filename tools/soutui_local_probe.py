"""取证：搜推「发图文」本地上传塞完文件后，平台怎么给反馈（每 2 秒一帧，30 秒收工）。

用法：
    python tools/soutui_local_probe.py [run_id] [product_id] [idx]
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

ARGS = sys.argv[1:]
RUN_ID = ARGS[0] if len(ARGS) > 0 else "bs-1796185061-3987267d"
PRODUCT = ARGS[1] if len(ARGS) > 1 else "1076320412503"
IDX = int(ARGS[2]) if len(ARGS) > 2 else 1
SHOP = "basichouse_jituan"


def main():
    # 复用 enqueue_soutui_image 的 payload（图片路径/压缩/关键词都对），只改成取证模式
    with db.connect() as connection:
        payload = None
        post = connection.execute(
            "SELECT image_keys, title, body FROM buyershow_posts WHERE run_id=? AND product_id=?"
            " AND idx=?", (RUN_ID, PRODUCT, IDX)).fetchone()
        if post is None:
            print("没有这一篇")
            return 1
        keyword = engine.soutui_upload_keyword(RUN_ID, PRODUCT, IDX)
        paths = []
        root = Path(db.DATA).resolve().parent
        for key in json.loads(post["image_keys"] or "[]"):
            text = str(key or "")
            if text.startswith("local:"):
                target = (root / text.split(":", 1)[1]).resolve()
                if target.is_file():
                    paths.append(str(target))
        paths, note = engine.compress_for_upload(
            paths, f"{RUN_ID}-{PRODUCT}-p{IDX}", max_side=1440, quality=88, name_prefix=keyword)
        print("压缩：", note)
        payload = {"module": "content", "shop_id": SHOP, "product_id": PRODUCT, "form": "image",
                   "image_paths": paths, "local_probe": True, "space_keyword": "",
                   "local_keyword": keyword, "local_upload": True,
                   "title": str(post["title"] or "")[:20],
                   "caption": str(post["body"] or "")[:1000], "confirm": False,
                   "buyershow": {"run_id": RUN_ID, "product_id": PRODUCT, "idx": IDX},
                   "url": "https://myseller.taobao.com/home.htm/material-center"
                          "/material-management?tab=recommend"}
        rpa_id = uuid4().hex
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_image', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队取证：", rpa_id)
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            out = ROOT / "data" / f"_localprobe_{rpa_id[:8]}.txt"
            lines = [f"status={row['status']} state={data.get('state')}",
                     f"message={data.get('message')}", "-" * 50]
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            out.write_text("\n".join(lines), encoding="utf-8")
            print("状态:", row["status"], "| 明细写到", out)
            return 0
    print("超时")
    return 0


if __name__ == "__main__":
    sys.exit(main())
