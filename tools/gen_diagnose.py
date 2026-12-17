# -*- coding: utf-8 -*-
"""生图卡住诊断：看篇卡在哪个状态、错在哪、队列有没有堵。

背景：运营反馈「生图确实停了」，但侧边栏显示的是「调度引擎未连接」（已证明那是
/api/overview 500 导致的误报）。真正的原因得看 buyershow_posts 的状态分布和 error 内容。

只读（mode=ro），跑的时候中台可以正常出图，不需要重启。

用法：
    python tools/gen_diagnose.py
"""
from __future__ import annotations

import io
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"


def line(title):
    print(f"\n{'=' * 62}\n{title}\n{'=' * 62}")


def main() -> int:
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    now = datetime.now(timezone.utc)

    def one(sql, params=()):
        try:
            return connection.execute(sql, params).fetchone()[0]
        except sqlite3.OperationalError:
            return 0

    line("1. 篇状态分布（buyershow_posts）")
    for row in connection.execute(
            "SELECT status, COUNT(*) AS n FROM buyershow_posts"
            " GROUP BY status ORDER BY n DESC"):
        print(f"   {row['status']:<14} {row['n']}")

    line("2. 最近活动：5 / 15 / 60 分钟内有多少篇被更新过")
    for minutes in (5, 15, 60):
        cutoff = (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        count = one("SELECT COUNT(*) FROM buyershow_posts WHERE updated_at>=?", (cutoff,))
        print(f"   近 {minutes:>2} 分钟：{count} 篇有更新")
    latest = connection.execute(
        "SELECT MAX(updated_at) FROM buyershow_posts").fetchone()[0]
    print(f"   最后更新时间：{latest}")
    print("   ↑ 如果这个时间停在几十分钟前，说明 tick() 没在推进")

    line("3. 卡住的篇在报什么错（按错误归类）")
    counter = Counter()
    for row in connection.execute(
            "SELECT status, error FROM buyershow_posts"
            " WHERE COALESCE(error,'')<>'' AND status IN ('new','generating','submitted','failed')"):
        text = str(row["error"] or "")
        # 去掉冒号后面的波动内容，按错误类型聚合
        head = text.split("：")[0][:60] or "(空)"
        counter[f"{row['status']} ｜ {head}"] += 1
    if counter:
        for key, count in counter.most_common(12):
            print(f"   {count:>4} 次  {key}")
    else:
        print("   没有错误记录")

    line("4. 执行队列（rpa_queue）近 1 小时")
    cutoff = (now - timedelta(hours=1)).isoformat(timespec="seconds")
    rows = connection.execute(
        "SELECT action, status, COUNT(*) AS n FROM rpa_queue WHERE created_at>=?"
        " GROUP BY action, status ORDER BY n DESC", (cutoff,)).fetchall()
    if rows:
        for row in rows:
            print(f"   {row['action']:<24} {row['status']:<10} {row['n']}")
    else:
        print("   近 1 小时没有新任务")
    stale = one("SELECT COUNT(*) FROM rpa_queue WHERE status='claimed'")
    print(f"   累计 claimed 残留：{stale} 条  ← 大于 0 说明扩展接了单没回执")

    line("5. 当前通道设置")
    try:
        for row in connection.execute(
                "SELECT key, value FROM settings WHERE key IN"
                " ('buyershow_provider','buyershow_text_provider','buyershow_jimeng_model')"):
            print(f"   {row['key']:<26} {row['value']}")
    except sqlite3.OperationalError:
        print("   读不到 settings")

    line("6. 最近 10 篇的明细（状态 / 错误 / 时间）")
    for row in connection.execute(
            "SELECT product_id, idx, status, error, updated_at FROM buyershow_posts"
            " ORDER BY updated_at DESC LIMIT 10"):
        print(f"   {str(row['updated_at'] or '')[:16]}  商品{row['product_id']}"
              f" 第{row['idx']}篇  {row['status']:<12} {str(row['error'] or '')[:50]}")

    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
