"""给历史商品补「款号」映射（走 h5api 商品详情里的「货号/商家编码」）。

用法：
    python tools/fill_style_codes.py <run_id|商品ID,商品ID,...>     # 只补映射
    python tools/fill_style_codes.py <run_id> --rename             # 顺便把今天已归档的目录改成 <款号>-<商品ID>
"""

import io
import json
import re
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

TARGET = sys.argv[1] if len(sys.argv) > 1 else "bs-1796185061-3987267d"
RENAME = "--rename" in sys.argv
SHOP = "basichouse_jituan"


def products_of(target):
    if re.fullmatch(r"[0-9,]+", target):
        return [item.strip() for item in target.split(",") if item.strip()]
    with db.connect() as connection:
        rows = connection.execute("SELECT DISTINCT product_id FROM buyershow_posts"
                                  " WHERE run_id=?", (target,)).fetchall()
        return sorted(str(row["product_id"]) for row in rows)


def fetch_code(product_id):
    payload = {"module": "content", "shop_id": SHOP, "product_id": product_id}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'style_code_fetch', ?, 'queued', NULL, '',"
            " '{}', ?, ?)", (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(3)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            return str(facts.get("style_code") or ""), str(data.get("message") or "")[:120]
    return "", "超时"


def main():
    products = products_of(TARGET)
    print(f"待补款号 {len(products)} 个商品")
    filled = {}
    for product_id in products:
        existing = None
        with db.connect() as connection:
            row = connection.execute("SELECT style_code FROM style_mappings WHERE product_id=?",
                                     (product_id,)).fetchone()
            existing = str(row["style_code"] or "") if row else ""
        if existing:
            filled[product_id] = existing
            print(f"  {product_id}: 已有 {existing}（跳过）")
            continue
        code, message = fetch_code(product_id)
        print(f"  {product_id}: {code or '未取到'}｜{message}")
        if code:
            filled[product_id] = code
            with db.connect() as connection:
                connection.execute(
                    "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT(shop_id, product_id) DO UPDATE SET"
                    " style_code=excluded.style_code, updated_at=excluded.updated_at",
                    (SHOP, product_id, code, db.now()))
    print(f"补到款号 {len(filled)} 个")

    if RENAME and filled:
        from contentops import archive as archive_module
        with db.connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT product_id, archive_dir FROM buyershow_posts"
                " WHERE COALESCE(archive_dir,'')<>''").fetchall()
            renamed = 0
            for row in rows:
                product_id = str(row["product_id"])
                code = filled.get(product_id) or archive_module.style_code_for(connection, SHOP, product_id)
                current = Path(str(row["archive_dir"]))
                if not code or not current.is_dir() or current.name == f"{code}-{product_id}":
                    continue
                target = current.parent / f"{code}-{product_id}"
                try:
                    if not target.exists():
                        current.rename(target)
                        renamed += 1
                    connection.execute(
                        "UPDATE buyershow_posts SET archive_dir=? WHERE product_id=? AND archive_dir=?",
                        (str(target), product_id, str(row["archive_dir"])))
                except OSError as error:
                    print(f"  重命名失败 {current.name}：{error}")
            print(f"重命名归档目录 {renamed} 个")


if __name__ == "__main__":
    main()
