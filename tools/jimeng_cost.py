# -*- coding: utf-8 -*-
"""统计即梦出图的真实积分消耗（一笔一篇 vs 一张）。

积分不是写死的：来自即梦 CLI 回执的 `data.quote.maxCredits`（见 jimeng_image.py:11），
所以只能从库里已记录的 points 统计出来。

数据来源：
    image_lab_posts.points    实验台每篇（一次调用出 4 张）消耗
    buyershow_posts.points    生产链每篇（provider=jimeng 时才有值）

只读（mode=ro），不影响在跑的任务。

用法：
    python tools/jimeng_cost.py
"""
from __future__ import annotations

import io
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"


def line(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def main() -> int:
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    line("1. 实验台（image_lab）：每篇 = 一次调用 = 4 张")
    rows = connection.execute(
        "SELECT points, COUNT(*) AS n FROM image_lab_posts"
        " WHERE status='done' GROUP BY points ORDER BY n DESC").fetchall()
    if rows:
        total_posts = sum(row["n"] for row in rows)
        total_points = sum((row["points"] or 0) * row["n"] for row in rows)
        for row in rows:
            print(f"   每篇 {row['points']} 分：{row['n']} 篇")
        print(f"\n   合计 {total_posts} 篇 / {total_points} 分"
              f"｜平均 {total_points / max(1, total_posts):.2f} 分/篇")
        print(f"   → 单张约 {total_points / max(1, total_posts * 4):.2f} 分（按每篇 4 张算）")
    else:
        print("   没有已完成的实验台篇")

    line("2. 生产链（buyershow）：provider=jimeng 的篇")
    row = connection.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(p.points),0) AS total"
        " FROM buyershow_posts p JOIN buyershow_runs r ON r.run_id=p.run_id"
        " WHERE COALESCE(r.provider,'')='jimeng' AND p.status='generated'").fetchone()
    print(f"   已出图 {row['n']} 篇｜累计 {row['total']} 分"
          f"｜平均 {row['total'] / max(1, row['n']):.2f} 分/篇")

    rows = connection.execute(
        "SELECT p.points, COUNT(*) AS n FROM buyershow_posts p"
        " JOIN buyershow_runs r ON r.run_id=p.run_id"
        " WHERE COALESCE(r.provider,'')='jimeng' AND p.status='generated'"
        " GROUP BY p.points ORDER BY n DESC LIMIT 8").fetchall()
    for item in rows:
        print(f"      每篇 {item['points']} 分：{item['n']} 篇")

    line("3. 当前模型与画幅设置（影响单价）")
    for key in ("buyershow_jimeng_model", "buyershow_provider"):
        try:
            found = connection.execute(
                "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            print(f"   {key:<26} {found['value'] if found else '(未设置)'}")
        except sqlite3.OperationalError:
            print(f"   {key:<26} 读不到")

    line("4. 结论")
    print("   · 一次调用固定出 4 张，扣的是这一整次的分（不是按张扣）")
    print("   · 单价随模型/画幅/清晰度变化，以库里记录的 points 为准")
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
