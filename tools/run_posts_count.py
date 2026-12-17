# -*- coding: utf-8 -*-
"""查某个批次的篇构成：总数、出图数、搜推状态分布，用来核对「批量排队」的篇数对不对。

背景（2026-12-09）：
    页面上「批量排队搜推发布」提示「已排队 11 篇｜跳过 0 篇」，
    但选中的批次列表显示 110 篇 / 96 篇 —— 数字对不上，需要核对真实数据。

只读（mode=ro）。

用法：
    python tools/run_posts_count.py                 # 列出所有批次的总篇数
    python tools/run_posts_count.py bs-1796791005-9cb17038
    python tools/run_posts_count.py bs-xxx bs-yyy
"""
from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"


def describe(connection, run_id):
    counts = connection.execute(
        "SELECT COALESCE(NULLIF(status,''),'(空)') AS v, COUNT(*) AS n FROM buyershow_posts"
        " WHERE run_id=? GROUP BY v ORDER BY n DESC", (run_id,)).fetchall()
    total = sum(row["n"] for row in counts)
    soutui = connection.execute(
        "SELECT COALESCE(NULLIF(soutui_status,''),'(未发)') AS v, COUNT(*) AS n"
        " FROM buyershow_posts WHERE run_id=? GROUP BY v ORDER BY n DESC", (run_id,)).fetchall()
    # 「批量排队」实际会挑的篇：status=generated 且 soutui 不是 published/slot_full
    eligible = connection.execute(
        "SELECT COUNT(*) FROM buyershow_posts WHERE run_id=? AND status='generated'"
        " AND COALESCE(soutui_status,'') NOT IN ('published','slot_full')", (run_id,)).fetchone()[0]
    print(f"\n=== {run_id}")
    print(f"   总篇数：{total}")
    print(f"   status 分布：" + "｜".join(f"{row['v']}={row['n']}" for row in counts))
    print(f"   soutui 分布：" + "｜".join(f"{row['v']}={row['n']}" for row in soutui))
    print(f"   → 批量排队会挑出：{eligible} 篇")


def main() -> int:
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    args = sys.argv[1:]
    if args:
        for run_id in args:
            describe(connection, run_id)
    else:
        print("== 各批次总篇数（按时间倒序前 20）")
        for row in connection.execute(
                "SELECT r.run_id, r.created_at, COUNT(p.run_id) AS total"
                " FROM buyershow_runs r LEFT JOIN buyershow_posts p ON p.run_id=r.run_id"
                " GROUP BY r.run_id ORDER BY r.created_at DESC LIMIT 20"):
            print(f"   {row['run_id']}  {row['total']:>4} 篇  {str(row['created_at'] or '')[:16]}")
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
