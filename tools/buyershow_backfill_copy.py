"""给即梦批次的篇补上文案（title/body/topics）——老批次当时没写，审核时「复制文案」是空的。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    run_id = sys.argv[1] if len(sys.argv) > 1 else ""
    sql = ("SELECT p.run_id, p.product_id, p.idx, p.title, i.copies FROM buyershow_posts p"
           " JOIN buyershow_items i ON i.run_id=p.run_id AND i.product_id=p.product_id"
           " WHERE p.status='generated'")
    params = ()
    if run_id:
        sql += " AND p.run_id=?"
        params = (run_id,)
    filled = 0
    with db.connect() as connection:
        for row in connection.execute(sql, params).fetchall():
            data = dict(row)
            if str(data.get("title") or "").strip():
                continue
            copies = json.loads(data.get("copies") or "[]")
            if not copies:
                continue
            idx = int(data["idx"])
            item = copies[(idx - 1) % len(copies)]
            connection.execute(
                "UPDATE buyershow_posts SET title=?, body=?, topics=?, updated_at=?"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (str(item.get("title") or "")[:60], str(item.get("body") or "")[:1000],
                 json.dumps(item.get("topics") or [], ensure_ascii=False), db.now(),
                 data["run_id"], data["product_id"], idx))
            filled += 1
    print(f"补了 {filled} 篇的文案")


if __name__ == "__main__":
    main()
