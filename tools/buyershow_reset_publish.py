"""把一批买家秀的「图片空间上传」重置成待提交（用于换关键词/换取图地址后重跑）。

做三件事：
1. 取消这批篇还挂在队列里的上传任务（queued 的一律 cancelled，避免和重提冲突）；
2. 把篇的 publish 改回 pending，清掉 space_state / space_rpa / error；
3. 打印重置结果。

用法：
  python tools/buyershow_reset_publish.py                 # 只处理 upload_failed 的篇
  python tools/buyershow_reset_publish.py bs-xxxx         # 指定批次
  python tools/buyershow_reset_publish.py bs-xxxx all     # 连 uploading 的一起重置
"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else ""
MODE = sys.argv[2] if len(sys.argv) > 2 else "failed"


def main():
    states = ["upload_failed"] if MODE == "failed" else ["upload_failed", "uploading"]
    marks = ",".join("?" for _ in states)
    sql = f"SELECT run_id, product_id, idx, publish, space_rpa FROM buyershow_posts WHERE publish IN ({marks})"
    params = list(states)
    if RUN:
        sql += " AND run_id=?"
        params.append(RUN)
    with db.connect() as connection:
        rows = [dict(row) for row in connection.execute(sql, params)]
        if not rows:
            print("没有需要重置的篇")
            return
        cancelled = 0
        for row in rows:
            if row.get("space_rpa"):
                cancelled += connection.execute(
                    "UPDATE rpa_queue SET status='cancelled', updated_at=?"
                    " WHERE rpa_id=? AND status IN ('queued','claimed')",
                    (db.now(), row["space_rpa"])).rowcount
            connection.execute(
                "UPDATE buyershow_posts SET publish='pending', space_state='', space_rpa='',"
                " error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                (db.now(), row["run_id"], row["product_id"], row["idx"]))
            print(f"  重置 {row['run_id']} {row['product_id']} p{row['idx']}"
                  f"（原 {row['publish']}）")
        print(f"共重置 {len(rows)} 篇，取消队列任务 {cancelled} 条")


if __name__ == "__main__":
    main()
