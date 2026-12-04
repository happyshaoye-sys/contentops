"""看某篇的视频生成状态（轮询用，输出一行）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796102540-cd58b43b"
PRODUCT = sys.argv[2] if len(sys.argv) > 2 else "979734579639"
IDX = int(sys.argv[3]) if len(sys.argv) > 3 else 1


def main():
    with db.connect() as connection:
        row = connection.execute(
            "SELECT video_status, video_key, video_archive_dir, error FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", (RUN, PRODUCT, IDX)).fetchone()
    if row is None:
        print("没有这一篇")
        return
    print(f"{row['video_status'] or '-'} | {(row['video_key'] or '-')[-42:]}"
          f" | {(row['video_archive_dir'] or '-')[-38:]} | {(row['error'] or '')[:70]}")


if __name__ == "__main__":
    main()
