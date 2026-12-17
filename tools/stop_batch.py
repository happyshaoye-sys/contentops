# -*- coding: utf-8 -*-
"""直接终止一个买家秀批次（绕开 HTTP 接口）。

为什么需要它（2026-12-09）：
    页面点「终止这批」报「本机服务处理失败」——和 /api/overview 500 同一个根因：
    出图线程持续写库，Flask 请求抢不到写锁，20 秒超时后返回 500。
    这个脚本直接连 SQLite，把 busy_timeout 拉到 120 秒并重试，比走 HTTP 稳得多。

做的事和 buyershow.stop_run() 一致：
    1. 该批次里 new/submitted/generating 的篇 → cancelled
    2. buyershow_runs.status → cancelled（tick 之后不再推进这一批）
    3. 属于本批、还在排队的 collect_product 任务 → cancelled

用法：
    python tools/stop_batch.py --list                 # 先看哪些批次有在跑的篇
    python tools/stop_batch.py bs-1796790882-383955e7            # 预览
    python tools/stop_batch.py bs-1796790882-383955e7 --apply    # 真终止

注意：**不会**取消已经提交给平台的篇（点数不退），它们会自己落成 generated/failed。
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"
ACTIVE = ("new", "submitted", "generating")


def connect():
    # 关键：busy_timeout 120 秒，比中台的 20 秒宽得多，出图线程写库时也能等到
    connection = sqlite3.connect(DB, timeout=120)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=120000")
    return connection


def retry(connection, action, attempts=5):
    """撞锁就重试：SQLite 的 database is locked 是可恢复的。"""
    last = None
    for index in range(attempts):
        try:
            return action()
        except sqlite3.OperationalError as error:
            last = error
            if "locked" not in str(error) and "busy" not in str(error):
                raise
            wait = 2 * (index + 1)
            print(f"   撞锁（{error}），{wait} 秒后重试…")
            time.sleep(wait)
    raise last


def list_runs(connection):
    print("== 有在跑/排队篇的批次")
    for row in connection.execute(
            "SELECT r.run_id, r.status, COUNT(p.run_id) AS live"
            " FROM buyershow_runs r JOIN buyershow_posts p ON p.run_id=r.run_id"
            f" WHERE p.status IN {ACTIVE} GROUP BY r.run_id ORDER BY live DESC"):
        print(f"   {row['run_id']}  批次状态={row['status']:<12} 在跑/排队 {row['live']} 篇")


def stop(connection, run_id, apply):
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        print(f"批次不存在：{run_id}")
        return 1
    before = {row["status"]: row["n"] for row in connection.execute(
        "SELECT status, COUNT(*) AS n FROM buyershow_posts WHERE run_id=? GROUP BY 1", (run_id,))}
    active = sum(before.get(state, 0) for state in ACTIVE)
    print(f"\n批次 {run_id}（当前 {run['status']}）")
    print(f"   终止前：{before}")
    print(f"   将取消 {active} 篇（new/submitted/generating）")
    if not apply:
        print("\n预览。加 --apply 真终止。")
        return 0

    def work():
        changed = connection.execute(
            "UPDATE buyershow_posts SET status='cancelled', error='人工终止（脚本）', updated_at=?"
            " WHERE run_id=? AND status IN ('new','submitted','generating')",
            (time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), run_id)).rowcount
        connection.execute(
            "UPDATE buyershow_runs SET status='cancelled', updated_at=? WHERE run_id=?",
            (time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), run_id))
        dropped = 0
        for row in connection.execute(
                "SELECT rpa_id, payload FROM rpa_queue WHERE action='collect_product'"
                " AND status='queued'").fetchall():
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                continue
            if str(payload.get("run_id") or "") != run_id:
                continue
            dropped += connection.execute(
                "UPDATE rpa_queue SET status='cancelled', updated_at=? WHERE rpa_id=? AND status='queued'",
                (time.strftime("%Y-%m-%dT%H:%M:%S+00:00"), row["rpa_id"])).rowcount
        connection.commit()
        return changed, dropped

    changed, dropped = retry(connection, work)
    print(f"\n已终止：取消 {changed} 篇｜撤销排队采集 {dropped} 个")
    print("刷新页面即可看到这些篇变成「已取消」。要在别的时间继续，用「恢复这批」。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="直接终止买家秀批次（绕开 HTTP）")
    parser.add_argument("run_id", nargs="?", default="")
    parser.add_argument("--list", action="store_true", help="列出有在跑篇的批次")
    parser.add_argument("--apply", action="store_true", help="真的写库（默认只预览）")
    args = parser.parse_args()

    connection = connect()
    try:
        if args.list or not args.run_id:
            list_runs(connection)
            return 0
        return stop(connection, args.run_id, args.apply)
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
