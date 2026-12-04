"""补一次：把「已出图但没归档目录」的篇补归档，并把盘上已有 4 张图的失败篇认回来。

用法：python tools/repair_run.py [run_id]
"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796185061-3987267d"


def main():
    with db.connect() as connection:
        adopted = buyershow.recover_jimeng(connection, RUN)
        print(f"认回 {len(adopted)} 篇：{[(row['product_id'], row['idx']) for row in adopted]}")
        # 再补一刀：库里已经存了 4 个有效 local 路径、但状态还是 failed 的篇，直接认成已出图
        import json as _json
        rescued = 0
        for row in connection.execute(
                "SELECT product_id, idx, image_keys FROM buyershow_posts"
                " WHERE run_id=? AND status='failed'", (RUN,)):
            try:
                keys = _json.loads(row["image_keys"] or "[]")
            except ValueError:
                keys = []
            paths = [ROOT / str(key).split(":", 1)[1] for key in keys
                     if str(key).startswith("local:")]
            paths = [path for path in paths if path.is_file()]
            if len(paths) != 4:
                continue
            connection.execute(
                "UPDATE buyershow_posts SET status='generated', error='', updated_at=?"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (db.now(), RUN, row["product_id"], row["idx"]))
            rescued += 1
            print(f"  认回（库里已有 4 张有效图）：{row['product_id']} p{row['idx']}")
        rows = connection.execute(
            "SELECT product_id, idx, image_keys, COALESCE(archive_dir,'') AS dir"
            " FROM buyershow_posts WHERE run_id=? AND status='generated'"
            " AND COALESCE(archive_dir,'')=''", (RUN,)).fetchall()
        print(f"仍缺归档目录 {len(rows)} 篇")
        fixed = 0
        for row in rows:
            keys = row["image_keys"] or "[]"
            paths = [ROOT / str(key).split(":", 1)[1] for key in
                     __import__("json").loads(keys) if str(key).startswith("local:")]
            paths = [path for path in paths if path.is_file()]
            if not paths:
                continue
            run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                     (RUN,)).fetchone()
            from contentops import archive as archive_module
            info = archive_module.archive_images(
                connection, shop_id=str(run["shop_id"] or ""), product_id=str(row["product_id"]),
                paths=paths, run_id=RUN)
            if info.get("ok") and info.get("dir"):
                connection.execute(
                    "UPDATE buyershow_posts SET archive_dir=?, updated_at=?"
                    " WHERE run_id=? AND product_id=? AND idx=?",
                    (str(info["dir"]), db.now(), RUN, row["product_id"], row["idx"]))
                fixed += 1
        print(f"补归档 {fixed} 篇")
        stats = {row["status"]: row["n"] for row in connection.execute(
            "SELECT status, COUNT(*) AS n FROM buyershow_posts WHERE run_id=? GROUP BY status",
            (RUN,))}
        print("批次状态:", stats)


if __name__ == "__main__":
    main()
