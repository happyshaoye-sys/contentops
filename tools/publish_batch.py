"""把批次里还没发的篇全部排进「光合发布」队列（逐篇排队，引擎串行执行）。

用法：python tools/publish_batch.py [run_id] [--dry]
"""

import io
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") \
    else "bs-1796185061-3987267d"
DRY = "--dry" in sys.argv
API = "http://127.0.0.1:18765/api/buyershow/guanghe"


def post(body):
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(API, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return {"error": error.read().decode("utf-8", "replace")[:160]}
    except Exception as error:  # noqa: BLE001
        return {"error": str(error)[:160]}


def main():
    with db.connect() as connection:
        rows = connection.execute(
            "SELECT product_id, idx FROM buyershow_posts WHERE run_id=?"
            " AND publish NOT IN ('published') AND status='generated'"
            " ORDER BY product_id, idx", (RUN,)).fetchall()
    print(f"待发 {len(rows)} 篇（dry={DRY}）")
    queued = 0
    failed = []
    for row in rows:
        result = post({"run_id": RUN, "product_id": str(row["product_id"]),
                       "idx": int(row["idx"]), "dry_run": DRY})
        if result.get("ok"):
            queued += 1
        else:
            failed.append(f"{row['product_id']}#{row['idx']}: {result.get('error')}")
    print(f"已排队 {queued} 篇，失败 {len(failed)} 篇")
    for item in failed[:10]:
        print("  ", item)


if __name__ == "__main__":
    main()
