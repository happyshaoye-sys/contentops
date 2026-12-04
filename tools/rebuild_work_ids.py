"""清空并按「发布回执」重建作品 ID（不按标题猜），然后可用 sync_guanghe_status.py 按 ID 回写状态。"""

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    with db.connect() as connection:
        connection.execute("UPDATE buyershow_posts SET guanghe_work_id='',"
                           " guanghe_work_status='', guanghe_checked_at=''"
                           " WHERE COALESCE(guanghe_work_id,'')<>''"
                           " OR COALESCE(guanghe_work_status,'')<>''")
        rows = [dict(row) for row in connection.execute(
            "SELECT run_id, product_id, idx, COALESCE(error,'') AS error"
            " FROM buyershow_posts WHERE publish='published'")]
        found = missing = 0
        for row in rows:
            hit = re.search(r"光合作品\s*(\d{10,24})", row["error"] or "")
            if not hit:
                missing += 1
                continue
            connection.execute(
                "UPDATE buyershow_posts SET guanghe_work_id=?, guanghe_work_status='待回采',"
                " updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                (hit.group(1), db.now(), row["run_id"], row["product_id"], row["idx"]))
            found += 1
        print(f"重建完成：有作品 ID {found} 篇｜回执里没作品 ID {missing} 篇")


if __name__ == "__main__":
    main()
