"""把历史「即梦通道」批次的 unit_points 归零（这些批次本来就不扣中台点数）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    with db.connect() as connection:
        cursor = connection.execute(
            "UPDATE buyershow_runs SET unit_points=0 WHERE provider='jimeng' AND unit_points<>0")
        print(f"已归零 {cursor.rowcount} 个批次")
        for row in connection.execute(
                "SELECT run_id, provider, unit_points, points, status FROM buyershow_runs"
                " ORDER BY created_at DESC LIMIT 5"):
            print(tuple(row))


if __name__ == "__main__":
    main()
