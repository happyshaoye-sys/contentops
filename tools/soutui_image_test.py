"""搜推素材「发图文」自检 / 发布。

用法：
    python tools/soutui_image_test.py                 # 默认这篇，只填不发
    python tools/soutui_image_test.py --publish       # 真的点确认
    python tools/soutui_image_test.py <run_id> <product_id> <idx>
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

ARGS = [item for item in sys.argv[1:] if not item.startswith("--")]
RUN_ID = ARGS[0] if len(ARGS) > 0 else "bs-1796102540-cd58b43b"
PRODUCT = ARGS[1] if len(ARGS) > 1 else "979734579639"
IDX = int(ARGS[2]) if len(ARGS) > 2 else 1
PUBLISH = "--publish" in sys.argv


def main():
    with db.connect() as connection:
        rpa_id, error = engine.enqueue_soutui_image(connection, RUN_ID, PRODUCT, IDX,
                                                    dry_run=not PUBLISH,
                                                    picks=[0, 1, 2, 3])
    if not rpa_id:
        print("排队失败：", error)
        return
    engine.wake()
    print(f"已排队（{'发布' if PUBLISH else '自检'}）：{rpa_id}")
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            out = ROOT / "data" / f"_imgtest_{rpa_id[:8]}.txt"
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
