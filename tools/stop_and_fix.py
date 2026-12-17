# -*- coding: utf-8 -*-
"""停机修复：把卡住的批次标成 cancelled，并把文本通道切到 local。

场景（2026-12-09）：
    中台 tick() 在**持有 SQLite 写锁**的情况下调用素材大师的 scene-plan，
    一次超时 60 秒 → 这 60 秒写锁不释放 → 所有写操作（终止批次、发布）全部
    database is locked，/api/overview 也要等 20 秒然后 500。

    而且它循环重试：超时 → 立刻再试 → 继续占锁。
    服务一启动就抢锁，所以**必须在服务停止时改库**，否则永远抢不到。

这个脚本要做的两件事：
    1. 把指定的批次 status 改成 cancelled（tick 就不会再推进它们）
    2. 把 buyershow_text_provider 改成 local（场景规划改用中台本地规划器，
       不再调素材大师，也就不会再出现 60 秒持锁）

用法（**先停服务再跑**）：
    # 1) 停服务
    #    Get-NetTCPConnection -LocalPort 18765 -State Listen | % { taskkill /PID $_.OwningProcess /F }
    # 2) 跑本脚本
    python tools/stop_and_fix.py                     # 预览
    python tools/stop_and_fix.py --apply             # 真改
    # 3) 再启动服务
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
LOCK = Path(__file__).resolve().parents[1] / "data" / "server.lock"


def main() -> int:
    parser = argparse.ArgumentParser(description="停机修复：停批次 + 切换文本通道")
    parser.add_argument("--apply", action="store_true", help="真写库（默认只预览）")
    parser.add_argument("--keep-provider", action="store_true", help="不改文本通道，只停批次")
    args = parser.parse_args()

    if LOCK.exists():
        print(f"[警告] {LOCK} 还存在，说明服务可能没停干净。")
        print("       如果这行下面报 database is locked，请先确认服务已停止。")
    else:
        print("[OK] server.lock 不存在，服务应该已停止")

    connection = sqlite3.connect(DB, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=30000")

    print("\n== 当前 running 的批次")
    runs = connection.execute(
        "SELECT run_id, status FROM buyershow_runs WHERE status='running'").fetchall()
    if not runs:
        print("   （没有）")
    for row in runs:
        live = connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE run_id=?"
            " AND status IN ('new','submitted','generating')", (row["run_id"],)).fetchone()[0]
        print(f"   {row['run_id']}  在跑/排队 {live} 篇")

    current = connection.execute(
        "SELECT value FROM settings WHERE key='buyershow_text_provider'").fetchone()
    print(f"\n== 当前文本通道 buyershow_text_provider = {current['value'] if current else '(未设置)'}")

    if not args.apply:
        print("\n预览。加 --apply 真改。")
        connection.close()
        return 0

    now = time.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    changed = 0
    for row in runs:
        changed += connection.execute(
            "UPDATE buyershow_runs SET status='cancelled', updated_at=? WHERE run_id=?",
            (now, row["run_id"])).rowcount
    print(f"\n已终止 {changed} 个 running 批次")

    if not args.keep_provider:
        connection.execute(
            "INSERT INTO settings VALUES ('buyershow_text_provider', ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ('"local"', now))
        print("已把 buyershow_text_provider 切成 local"
              "（场景规划/文案改用中台本地版，不再调素材大师）")

    connection.commit()
    connection.close()
    print("\n完成。现在可以启动服务了：.\\启动中台.cmd server")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
