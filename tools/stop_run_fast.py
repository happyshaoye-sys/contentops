# -*- coding: utf-8 -*-
"""快速终止批次：只改 buyershow_runs 一行，让 tick() 立刻不再推进它。

为什么单独一个工具（2026-12-09）：
    stop_batch.py 要改「批次状态 + N 篇状态 + 采集任务」，是多条 UPDATE 的大事务，
    出图线程持续写库时很容易长时间抢不到锁（最坏 5×120 秒）。
    这里只做**一条单行 UPDATE**，锁窗口极短，几十毫秒就能提交。

原理（buyershow.stop_run 的注释原话）：
    「批次转 cancelled 之后 tick 不再推进它，也不会再往平台上提交新的篇」
    所以只要把批次状态改掉，那些卡在 new 的篇就**不会再被重试**，
    物理上已经停了，剩下的状态清理可以等闲下来再做。

用法：
    python tools/stop_run_fast.py --list
    python tools/stop_run_fast.py bs-1796790882-383955e7 --apply
"""
from __future__ import annotations

import argparse
import io
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"


def main() -> int:
    parser = argparse.ArgumentParser(description="只改批次状态，让 tick 不再推进")
    parser.add_argument("run_id", nargs="?", default="")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--apply", action="store_true", help="真写库（默认只预览）")
    args = parser.parse_args()

    # 等锁只等 10 秒，抢不到就快失败，不要让人干等
    connection = sqlite3.connect(DB, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=10000")

    if args.list or not args.run_id:
        print("== 当前 running 的批次")
        for row in connection.execute(
                "SELECT run_id, status, updated_at FROM buyershow_runs"
                " WHERE status='running' ORDER BY updated_at DESC"):
            live = connection.execute(
                "SELECT COUNT(*) FROM buyershow_posts WHERE run_id=?"
                " AND status IN ('new','submitted','generating')", (row["run_id"],)).fetchone()[0]
            print(f"   {row['run_id']}  {row['status']:<10} 在跑/排队 {live} 篇  {row['updated_at']}")
        connection.close()
        return 0

    row = connection.execute("SELECT status FROM buyershow_runs WHERE run_id=?",
                             (args.run_id,)).fetchone()
    if row is None:
        print(f"批次不存在：{args.run_id}")
        connection.close()
        return 1
    print(f"批次 {args.run_id} 当前状态：{row['status']}")
    if not args.apply:
        print("预览。加 --apply 真改（只改这一行）。")
        connection.close()
        return 0

    for attempt in range(3):
        try:
            connection.execute(
                "UPDATE buyershow_runs SET status='cancelled', updated_at=? WHERE run_id=?",
                (time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), args.run_id))
            connection.commit()
            print("已终止：批次状态 running → cancelled")
            print("tick() 不会再推进这一批。刷新页面，那些排队中的篇不会再重试。")
            print("（篇的 status 还停在 new，等空闲时可用 stop_batch.py 清理）")
            connection.close()
            return 0
        except sqlite3.OperationalError as error:
            print(f"   第 {attempt + 1} 次撞锁：{error}")
            time.sleep(1)
    print("\n三次都被锁住。说明写锁被占得很死——先别管它，")
    print("等出图线程闲下来（或停掉浏览器里的出图操作）再跑一次。")
    connection.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
