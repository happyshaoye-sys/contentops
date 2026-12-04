"""一次性修补：取消重复的上传任务，把篇恢复成 space_ready（图片空间里确实已有 4 张）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

DUP_JOB = "f940c7661f2c4e9dbfe4ef37263d0327"
RUN = "bs-1796032940-db6e728f"
OK_JOB = "be99b0291a7e47ee948cba5dda344e84"
PRODUCT, IDX = "1000006456772", 2


def main():
    with db.connect() as connection:
        cancelled = connection.execute(
            "UPDATE rpa_queue SET status='cancelled', updated_at=?"
            " WHERE rpa_id=? AND status IN ('queued','claimed')", (db.now(), DUP_JOB)).rowcount
        connection.execute(
            "UPDATE buyershow_posts SET publish='space_ready', space_state='verified',"
            " space_rpa=?, error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
            (OK_JOB, db.now(), RUN, PRODUCT, IDX))
        row = connection.execute(
            "SELECT publish, space_state, space_keyword FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", (RUN, PRODUCT, IDX)).fetchone()
        print(f"取消重复任务 {cancelled} 条；{PRODUCT} p{IDX} → {tuple(row)}")


if __name__ == "__main__":
    main()
