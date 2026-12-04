"""按作品 ID 逐个搜索，回写光合状态到买家秀（精准，不受分页影响）。

用法：python tools/sync_guanghe_status.py [--run RUN_ID] [--limit 60]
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

SHOP = "basichouse_jituan"
ARGS = sys.argv[1:]
RUN = ""
LIMIT = 60
if "--run" in ARGS:
    try:
        RUN = ARGS[ARGS.index("--run") + 1]
    except IndexError:
        RUN = ""
if "--limit" in ARGS:
    try:
        LIMIT = int(ARGS[ARGS.index("--limit") + 1])
    except (IndexError, ValueError):
        LIMIT = 60


def main():
    with db.connect() as connection:
        sql = ("SELECT run_id, product_id, idx, guanghe_work_id FROM buyershow_posts"
               " WHERE COALESCE(guanghe_work_id,'')<>''")
        params = ()
        if RUN:
            sql += " AND run_id=?"
            params = (RUN,)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        rows = [dict(row) for row in connection.execute(sql, params + (LIMIT,))]
    if not rows:
        print("没有带作品 ID 的篇")
        return
    ids = sorted({str(row["guanghe_work_id"]) for row in rows})
    print(f"回采 {len(ids)} 个作品（覆盖 {len(rows)} 篇）")
    payload = {"module": "content", "shop_id": SHOP, "ids": ids,
               "url": "https://creator.guanghe.taobao.com/page/workspace/tb"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'guanghe_work_status', ?, 'queued', NULL, '',"
            " '{}', ?, ?)", (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False),
                             db.now(), db.now()))
    engine.wake()
    works = []
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            works = (data.get("facts") or {}).get("works") or []
            print("状态:", row["status"], "|", str(data.get("message"))[:120])
            break
    if not works:
        print("没读到作品，先不动数据库")
        return
    status_by_id = {str(work.get("id")): str(work.get("status") or "未知") for work in works}
    with db.connect() as connection:
        hit = miss = 0
        for row in rows:
            status = status_by_id.get(str(row["guanghe_work_id"]))
            if not status:
                miss += 1
                continue
            connection.execute(
                "UPDATE buyershow_posts SET guanghe_work_status=?, guanghe_checked_at=?,"
                " updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                (status, db.now(), db.now(), row["run_id"], row["product_id"], row["idx"]))
            hit += 1
        print(f"回写 {hit} 篇｜没采到状态 {miss} 篇")
        stats = connection.execute(
            "SELECT COALESCE(guanghe_work_status,'') AS s, COUNT(*) AS n FROM buyershow_posts"
            " WHERE COALESCE(guanghe_work_id,'')<>'' GROUP BY s").fetchall()
        print("状态分布：", {row["s"] or "(空)": row["n"] for row in stats})


if __name__ == "__main__":
    main()
