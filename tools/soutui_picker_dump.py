"""取证：「选择图片」弹层到底在哪个帧、有哪些可点元素。

用法：python tools/soutui_picker_dump.py [run_id] [product_id] [idx]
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
RUN_ID = ARGS[0] if len(ARGS) > 0 else "bs-1796032940-db6e728f"
PRODUCT = ARGS[1] if len(ARGS) > 1 else "979734579639"
IDX = int(ARGS[2]) if len(ARGS) > 2 else 3
SHOP = "basichouse_jituan"


def main():
    payload = {"module": "content", "shop_id": SHOP, "product_id": PRODUCT, "form": "image",
               "image_paths": [], "title": "取证", "caption": "取证", "confirm": False,
               "dump_picker": True, "capture_api": True,
               "space_keyword": "种草6e728f-9639p3",
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_image', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队取证：", rpa_id)
    deadline = time.time() + 420
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            out = ROOT / "data" / f"_picker_{rpa_id[:8]}.txt"
            lines = [f"status={row['status']} state={data.get('state')}",
                     f"message={data.get('message')}", "-" * 50]
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            traces = facts.get("traces") or []
            if traces:
                lines.append("=" * 50)
                for trace in traces:
                    lines.append(f"[{trace.get('method')}] {trace.get('api') or ''}")
                    lines.append("  URL: " + str(trace.get("url"))[:1500])
                    if trace.get("postData"):
                        lines.append("  POST: " + str(trace.get("postData"))[:600])
            out.write_text("\n".join(lines), encoding="utf-8")
            print("状态:", row["status"], "| 明细写到", out)
            return
    print("超时")


if __name__ == "__main__":
    main()
