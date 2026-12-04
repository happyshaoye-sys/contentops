"""看即梦视频链路有没有真跑过（jimeng_jobs / task_events / 产物）。"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    with db.connect() as connection:
        total = connection.execute("SELECT COUNT(*) n FROM jimeng_jobs").fetchone()["n"]
        print(f"jimeng_jobs 共 {total} 条")
        for row in connection.execute(
                "SELECT * FROM jimeng_jobs ORDER BY rowid DESC LIMIT 6"):
            data = dict(row)
            print("  ", {key: str(data[key])[:26] for key in list(data)[:6]})

        print("\ntask_events 最近 6 条：")
        for row in connection.execute(
                "SELECT * FROM task_events ORDER BY rowid DESC LIMIT 6"):
            data = dict(row)
            print("  ", {key: str(data[key])[:30] for key in list(data)[:5]})

        counts = connection.execute(
            "SELECT status, COUNT(*) n FROM generations GROUP BY status").fetchall()
        print("\ngenerations 状态：", {row["status"]: row["n"] for row in counts})

    outs = list(Path("data/output").glob("*/video.mp4"))
    print(f"\ndata/output/*/video.mp4：{len(outs)} 个")
    for path in outs[:5]:
        print("  ", path, f"{path.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
