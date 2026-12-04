"""看某篇的正文/话题原文（排查文案重复、话题格式用）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796032940-db6e728f"
PRODUCT = sys.argv[2] if len(sys.argv) > 2 else "1000006456772"
IDX = int(sys.argv[3]) if len(sys.argv) > 3 else 2


def main():
    with db.connect() as connection:
        row = connection.execute(
            "SELECT title, body, topics FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", (RUN, PRODUCT, IDX)).fetchone()
        if row is None:
            print("没有这一篇")
            return
        print("TITLE :", repr(row["title"]))
        print("BODY  :", repr(row["body"]))
        print("TOPICS:", repr(row["topics"]))
        topics = json.loads(row["topics"] or "[]")
        print("话题拼接:", repr(" ".join(str(item) for item in topics)))


if __name__ == "__main__":
    main()
