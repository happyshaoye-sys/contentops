"""看最近的归档日志（证明自动归档真的跑了）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    with db.connect() as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(execution_logs)")]
        detail_column = "detail" if "detail" in columns else columns[-2]
        rows = connection.execute(
            "SELECT action, status, detail AS info, created_at FROM execution_logs"
            " WHERE action LIKE ? ORDER BY created_at DESC LIMIT 6", ("%归档%",)).fetchall()
    if not rows:
        print("没有归档日志")
        return
    for row in rows:
        print(f"{str(row['created_at'])[:19]} {row['status']:<4} {str(row['info'])[:160]}")


if __name__ == "__main__":
    main()
