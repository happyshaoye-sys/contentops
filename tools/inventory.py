"""盘点中台现状：路由分组、证据（队列里跑成功过的动作）、测试与前端视图。"""

import io
import json
import re
import sys
from collections import defaultdict

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def routes():
    src = open("contentops/api.py", encoding="utf-8").read()
    found = re.findall(r'@bp\.(get|post|route)\("([^"]+)"', src)
    groups = defaultdict(list)
    for method, path in found:
        parts = path.split("/")
        key = parts[2] if len(parts) > 2 else path
        groups[key].append(f"{method.upper()} {path}")
    return found, groups


def queue_evidence():
    with db.connect() as connection:
        rows = connection.execute(
            "SELECT action, status, COUNT(*) AS n, MAX(updated_at) AS last"
            " FROM rpa_queue GROUP BY action, status").fetchall()
    table = defaultdict(dict)
    for row in rows:
        table[row["action"]][row["status"]] = (row["n"], row["last"])
    return dict(table)


def main():
    found, groups = routes()
    print(f"# 路由总数 {len(found)}")
    for key in sorted(groups):
        print(f"\n## {key} ({len(groups[key])})")
        for item in sorted(groups[key]):
            print("   ", item)
    print("\n\n# 执行端动作实测（rpa_queue 累计）")
    for action in sorted(queue_evidence()):
        stats = queue_evidence()[action]
        parts = [f"{status}={n}（最近 {str(last)[:19]}）" for status, (n, last) in sorted(stats.items())]
        print(f"  {action:<28} " + " | ".join(parts))


if __name__ == "__main__":
    main()
