"""把「光合审核不通过」的篇排进「搜推素材 · 发图文」队列（逐篇排队，引擎串行执行）。

用法：
    python tools/soutui_batch.py                     # 只看清单（默认批次，不排队）
    python tools/soutui_batch.py --queue             # 真排队（会点确认发布）
    python tools/soutui_batch.py <run_id> --queue
    python tools/soutui_batch.py --queue --only 1076320412503:1,1076320412503:2

判据：`guanghe_work_status` 含「不通过」，且 `soutui_status` 还不是 published/queued。
"""

import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import _keyboot  # noqa: F401  —— 中台有登录闸门，脚本直连要带本机 key
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

API = "http://127.0.0.1:18765/api/buyershow/soutui-image"
ARGS = [item for item in sys.argv[1:] if not item.startswith("--")]
RUN = ARGS[0] if ARGS else "bs-1796185061-3987267d"
QUEUE = "--queue" in sys.argv
ONLY = ""
for index, item in enumerate(sys.argv):
    if item == "--only" and index + 1 < len(sys.argv):
        ONLY = sys.argv[index + 1]


def post(body):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(API, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return {"error": error.read().decode("utf-8", "replace")[:200]}
    except Exception as error:  # noqa: BLE001
        return {"error": str(error)[:200]}


def main():
    with db.connect() as connection:
        rows = connection.execute(
            "SELECT product_id, idx, guanghe_work_status, guanghe_work_id, soutui_status,"
            " publish, space_keyword FROM buyershow_posts WHERE run_id=?"
            " ORDER BY product_id, idx", (RUN,)).fetchall()
    wanted = []
    for row in rows:
        status = str(row["guanghe_work_status"] or "")
        if "不通过" not in status:
            continue
        if str(row["soutui_status"] or "") in ("published", "queued"):
            continue
        # 坑位已满：平台不让这个商品再挂搜推，排队也只会失败（先在平台侧删旧素材腾坑）
        if str(row["soutui_status"] or "") == "slot_full" and "--force" not in sys.argv:
            continue
        if ONLY:
            keys = {item.strip() for item in ONLY.split(",") if item.strip()}
            if f"{row['product_id']}:{row['idx']}" not in keys:
                continue
        wanted.append(row)
    print(f"批次 {RUN}：审核不通过且还没发搜推的 {len(wanted)} 篇"
          f"（{'排队发布' if QUEUE else '只看清单，加 --queue 才排队'}）")
    for row in wanted:
        keyword = str(row["space_keyword"] or "")
        print(f"  {row['product_id']}#{row['idx']}  光合={row['guanghe_work_status']}"
              f"  作品={row['guanghe_work_id'] or '-'}"
              f"  {'图片空间 ' + keyword if keyword else '本地上传'}")
    if not QUEUE:
        return 0
    # 先探一遍坑位：满的商品直接跳过，别白传 4 张图再被平台拦下来
    if "--no-probe" not in sys.argv and wanted:
        products = []
        for row in wanted:
            pid = str(row["product_id"])
            if pid not in products:
                products.append(pid)
        try:
            import soutui_slots  # noqa: E402  （同目录工具，复用同一套探测逻辑）

            with db.connect() as connection:
                run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                         (RUN,)).fetchone()
                shop = str(dict(run)["shop_id"]) if run is not None else "basichouse_jituan"
                slots = soutui_slots.probe(connection, products, shop)
                full = [pid for pid, info in slots.items() if (info or {}).get("slot_full")]
                if full:
                    connection.execute(
                        "UPDATE buyershow_posts SET soutui_status='slot_full', updated_at=?"
                        " WHERE run_id=? AND product_id IN (%s)"
                        " AND soutui_status NOT IN ('published')"
                        % ",".join("?" for _ in full),
                        (db.now(), RUN, *full))
                    print(f"坑位探测：{len(full)} 个商品坑位已满 → 跳过（{', '.join(full)}）")
                    wanted = [row for row in wanted if str(row["product_id"]) not in full]
                else:
                    print("坑位探测：都还能挂")
        except Exception as error:  # noqa: BLE001
            print(f"坑位探测没跑成（{error}），按原计划排队")
    queued = 0
    failed = []
    for row in wanted:
        result = post({"run_id": RUN, "product_id": str(row["product_id"]),
                       "idx": int(row["idx"]), "dry_run": False})
        if result.get("ok"):
            queued += 1
            with db.connect() as connection:
                connection.execute(
                    "UPDATE buyershow_posts SET soutui_status='queued', updated_at=?"
                    " WHERE run_id=? AND product_id=? AND idx=?",
                    (db.now(), RUN, str(row["product_id"]), int(row["idx"])))
        else:
            failed.append(f"{row['product_id']}#{row['idx']}: {result.get('error')}")
    print(f"已排队 {queued} 篇，失败 {len(failed)} 篇")
    for item in failed[:10]:
        print("  ", item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
