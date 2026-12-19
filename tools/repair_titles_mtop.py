"""用商品详情接口补回标题（后台抓的 HTML 标题是「商品详情」，画像会退化成「单品」）。

只改素材库 manifest 的 title 字段，不动主图。用法：

    python tools/repair_titles_mtop.py                 # 修最近批次里标题不可用的商品
    python tools/repair_titles_mtop.py 960249452950
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = __import__("io").TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine, scene_planner  # noqa: E402

import workflow as flow  # noqa: E402

PROBE_API = "mtop.taobao.pcdetail.data.get"


def detail_params(product_id):
    return {"id": str(product_id), "detail_v": "3.3.2", "exParams": "{}"}


def title_from_receipt(result):
    facts = (result or {}).get("facts") or {}
    text = facts.get("response") or ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return ""
    item = ((parsed.get("data") or {}).get("item") or {})
    return str(item.get("title") or "").strip()


def write_manifest_title(product_id, shop, title):
    directory = flow.browser_materials_path(product_id, shop)
    manifest = directory / "manifest.json"
    if not manifest.is_file():
        return False
    saved = json.loads(manifest.read_text(encoding="utf-8"))
    saved["title"] = title
    manifest.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    return True


def main():
    args = [value for value in sys.argv[1:] if value.strip()]
    if args:
        products, shop = args, "basichouse_jituan"
    else:
        with db.connect() as connection:
            run = connection.execute("SELECT run_id, shop_id FROM buyershow_runs"
                                     " ORDER BY created_at DESC LIMIT 1").fetchone()
            run_id, shop = run["run_id"], run["shop_id"]
            products = [row["product_id"] for row in connection.execute(
                "SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=?", (run_id,))]
    bad = []
    for product_id in products:
        materials = flow.load_browser_materials(product_id, shop, all_main_images=True) or {}
        if not scene_planner.title_ok(str(materials.get("title") or "")):
            bad.append(product_id)
    if not bad:
        print("标题都正常，不用补")
        return 0
    print("要补标题:", len(bad), "个")
    tasks = []
    with db.connect() as connection:
        for product_id in bad:
            rpa_id = engine.enqueue_page_mtop(connection, shop, PROBE_API, detail_params(product_id))
            tasks.append((product_id, rpa_id))
    engine.wake()
    deadline = time.time() + 900
    fixed = 0
    pending = list(tasks)
    while pending and time.time() < deadline:
        time.sleep(10)
        still = []
        for product_id, rpa_id in pending:
            with db.connect() as connection:
                row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                         (rpa_id,)).fetchone()
            if row and row["status"] in ("queued", "claimed"):
                still.append((product_id, rpa_id))
                continue
            title = title_from_receipt(json.loads(row["result"] or "{}") if row else {})
            ok = scene_planner.title_ok(title)
            if ok and write_manifest_title(product_id, shop, title):
                fixed += 1
                print(f"  {product_id} → {title[:40]}")
            else:
                print(f"  {product_id} 没拿到可用标题（{title[:30] or '空'}）")
        pending = still
    print(f"补好 {fixed} 个；仍待补 {len(pending)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
