"""提前探测搜推「坑位」：这些商品还能不能挂车（只读，不传图、不提交）。

背景：商品搜推坑位满了以后，平台会在「选择商品」弹层的商品卡片上印「坑位已满」，
勾选框点不动、点确定只会弹「至少选择1个商品」。等跑到发布流程里才发现就白跑一趟
（还要传 4 张图、填文案），所以先探一遍，满的直接跳过。

用法：
    python tools/soutui_slots.py                       # 探测本批还没发成功的商品（只看结果）
    python tools/soutui_slots.py --mark                # 顺手把已满的篇标成 slot_full（batch 会跳过）
    python tools/soutui_slots.py --products 1085430147946,1093845764087
    python tools/soutui_slots.py --run bs-xxxx --mark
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

DEFAULT_RUN = "bs-1796185061-3987267d"
URL = ("https://myseller.taobao.com/home.htm/material-center"
       "/material-management?tab=recommend")


def pending_products(connection, run_id):
    """本批「审核不通过 + 还没发成功」的商品（去重，保持顺序）。"""
    rows = connection.execute(
        "SELECT product_id, soutui_status FROM buyershow_posts WHERE run_id=?"
        " AND guanghe_work_status LIKE '%不通过%' ORDER BY product_id, idx", (run_id,)).fetchall()
    out = []
    for row in rows:
        status = str(row["soutui_status"] or "")
        if status in ("published", "queued"):
            continue
        if str(row["product_id"]) not in out:
            out.append(str(row["product_id"]))
    return out


def probe(connection, product_ids, shop_id, timeout=420):
    """排一条 soutui_slots 只读任务并等结果；返回 {product_id: {slot_full, text}}。"""
    payload = {"module": "content", "shop_id": shop_id, "product_ids": list(product_ids),
               "form": "image", "image_paths": [], "confirm": False, "reload_first": True,
               "url": URL}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_slots', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    connection.commit()  # 必须立刻提交：中台是另一个进程，不提交它就一直看不到这条任务
    engine.wake()
    print(f"已排队坑位探测 {rpa_id[:8]}：{len(product_ids)} 个商品")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(5)
        row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                 (rpa_id,)).fetchone()
        if row["status"] not in ("done", "failed"):
            continue
        data = json.loads(row["result"] or "{}")
        slots = (data.get("facts") or {}).get("slots") or []
        print(f"探测结束（{row['status']}）：{data.get('message')}")
        return {str(item.get("product_id")): item for item in slots}
    print("探测超时，按「未知」处理（不标记）")
    return {}


def main():
    args = sys.argv[1:]
    run_id = DEFAULT_RUN
    for index, item in enumerate(args):
        if item == "--run" and index + 1 < len(args):
            run_id = args[index + 1]
    mark = "--mark" in args
    products = []
    for index, item in enumerate(args):
        if item == "--products" and index + 1 < len(args):
            products = [row.strip() for row in args[index + 1].split(",") if row.strip()]

    with db.connect() as connection:
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        shop_id = str(dict(run)["shop_id"]) if run is not None else "basichouse_jituan"
        if not products:
            products = pending_products(connection, run_id)
        if not products:
            print("没有要探测的商品（都已经发过或已标记）")
            return 0
        print(f"探测 {len(products)} 个商品：{', '.join(products)}")
        slots = probe(connection, products, shop_id)
        if not slots:
            return 1
        full = []
        for pid in products:
            info = slots.get(pid) or {}
            flag = info.get("slot_full")
            print(f"  {pid}: {'坑位已满' if flag else ('可挂' if info else '未知')}"
                  f"  {str(info.get('text', ''))[:70]}")
            if flag:
                full.append(pid)
        if mark and full:
            # 只标记「审核不通过」的篇（batch 的取数口径），别把审核通过的篇也染成 slot_full
            updated = connection.execute(
                "UPDATE buyershow_posts SET soutui_status='slot_full', updated_at=?"
                " WHERE run_id=? AND product_id IN (%s)"
                " AND guanghe_work_status LIKE '%%不通过%%'"
                " AND soutui_status NOT IN ('published')"
                % ",".join("?" for _ in full),
                (db.now(), run_id, *full)).rowcount
            db.log(connection, shop_id, "rpa", "搜推坑位探测", "成功",
                   detail=f"坑位已满 {len(full)} 个商品，标记 {updated} 篇为 slot_full")
            print(f"已把 {len(full)} 个商品对应的 {updated} 篇标成 slot_full（batch 默认会跳过）")
        # 腾过坑的商品（这次探测判定「可挂」）要把 slot_full 复位，否则 batch 会一直跳过
        free = [pid for pid in products
                if pid in slots and not (slots.get(pid) or {}).get("slot_full")]
        if mark and free:
            reset = connection.execute(
                "UPDATE buyershow_posts SET soutui_status='', updated_at=?"
                " WHERE run_id=? AND product_id IN (%s) AND soutui_status='slot_full'"
                " AND guanghe_work_status LIKE '%%不通过%%'"
                % ",".join("?" for _ in free),
                (db.now(), run_id, *free)).rowcount
            print(f"坑位已腾开 {len(free)} 个商品 → 复位 {reset} 篇（可以重排了）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
