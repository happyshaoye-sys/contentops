"""列某批次的篇状态（含图片空间发布字段）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else ""


def main():
    sql = ("SELECT run_id, product_id, idx, status, publish, space_keyword, space_state,"
           " space_rpa, error FROM buyershow_posts")
    params = ()
    if RUN:
        sql += " WHERE run_id=?"
        params = (RUN,)
    sql += " ORDER BY run_id DESC, product_id, idx"
    with db.connect() as connection:
        for row in connection.execute(sql, params):
            data = dict(row)
            print(f"{data['run_id'][-12:]} {data['product_id']} p{data['idx']}"
                  f" {data['status']:<11} pub={data['publish']:<13}"
                  f" kw={(data['space_keyword'] or '-'):<16} state={(data['space_state'] or '-'):<12}"
                  f" {(data['error'] or '')[:40]}")


if __name__ == "__main__":
    main()
