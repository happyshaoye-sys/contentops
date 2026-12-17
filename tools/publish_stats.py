# -*- coding: utf-8 -*-
"""发布数据体检：搞清楚「发布」到底记在哪张表，给总览看板的口径定依据。

背景（2026-12-08）：
    总览「内容产出分层」里光合图文只有 57 篇，但运营说最近两天就发了 61 条，对不上。
    怀疑发布记录分散在多处：
        1. publishes        发布台账（有 publish_channel / position_type / published_at）
        2. buyershow_posts  买家秀/生图中心的篇（publish / soutui_status 两列）
        3. video_targets    视频仓库的坑位状态
        4. rpa_queue        执行端实际执行记录（action=content_publish 等）
    这个脚本把四处的数量全打出来，一次对照清楚。

用法（无参数，只读，不改任何数据）：
    python tools/publish_stats.py
"""
from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "jobs.sqlite3"


def line(title):
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def safe(connection, sql, params=()):
    try:
        return connection.execute(sql, params).fetchall()
    except sqlite3.OperationalError as error:
        print(f"  （查询失败：{error}）")
        return []


def main() -> int:
    if not DB.is_file():
        print(f"找不到数据库：{DB}")
        return 1
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    line("1. publishes（发布台账）")
    print(f"  总行数：{connection.execute('SELECT COUNT(*) FROM publishes').fetchone()[0]}")
    print("  按渠道：")
    for row in safe(connection, "SELECT publish_channel, COUNT(*) AS n FROM publishes"
                               " GROUP BY publish_channel ORDER BY n DESC"):
        print(f"      {row['publish_channel']:<16} {row['n']}")
    print("  按状态：")
    for row in safe(connection, "SELECT status, COUNT(*) AS n FROM publishes"
                               " GROUP BY status ORDER BY n DESC"):
        print(f"      {row['status']:<16} {row['n']}")
    print("  按天（最近 10 天）：")
    for row in safe(connection, "SELECT substr(created_at,1,10) AS day, COUNT(*) AS n"
                               " FROM publishes GROUP BY day ORDER BY day DESC LIMIT 10"):
        print(f"      {row['day']}  {row['n']}")

    line("2. buyershow_posts（图文：买家秀/生图中心）")
    print("  publish 列分布：")
    for row in safe(connection, "SELECT COALESCE(NULLIF(publish,''),'(空)') AS v, COUNT(*) AS n"
                               " FROM buyershow_posts GROUP BY v ORDER BY n DESC"):
        print(f"      {row['v']:<20} {row['n']}")
    print("  soutui_status 列分布：")
    for row in safe(connection, "SELECT COALESCE(NULLIF(soutui_status,''),'(空)') AS v, COUNT(*) AS n"
                               " FROM buyershow_posts GROUP BY v ORDER BY n DESC"):
        print(f"      {row['v']:<20} {row['n']}")
    print("  status 列分布：")
    for row in safe(connection, "SELECT COALESCE(NULLIF(status,''),'(空)') AS v, COUNT(*) AS n"
                               " FROM buyershow_posts GROUP BY v ORDER BY n DESC"):
        print(f"      {row['v']:<20} {row['n']}")

    line("3. video_targets（视频仓库坑位）")
    for row in safe(connection, "SELECT target, status, COUNT(*) AS n FROM video_targets"
                               " GROUP BY target, status ORDER BY target, n DESC"):
        print(f"      {row['target']:<8} {row['status']:<12} {row['n']}")

    line("4. rpa_queue（执行端实际执行）")
    for row in safe(connection, "SELECT action, status, COUNT(*) AS n FROM rpa_queue"
                               " WHERE action LIKE '%publish%' OR action LIKE '%guanghe%'"
                               " OR action LIKE '%soutui%'"
                               " GROUP BY action, status ORDER BY action, n DESC"):
        print(f"      {row['action']:<22} {row['status']:<10} {row['n']}")

    line("5. 汇总对照")
    publish_ok = connection.execute(
        "SELECT COUNT(*) FROM publishes WHERE status IN ('submitted','published')").fetchone()[0]
    bs_guanghe = connection.execute(
        "SELECT COUNT(*) FROM buyershow_posts WHERE publish='published'").fetchone()[0]
    bs_soutui = connection.execute(
        "SELECT COUNT(*) FROM buyershow_posts WHERE soutui_status='published'").fetchone()[0]
    queue_done = connection.execute(
        "SELECT COUNT(*) FROM rpa_queue WHERE action='content_publish' AND status='done'").fetchone()[0]
    print(f"  publishes 已提交/已发布          : {publish_ok}")
    print(f"  buyershow_posts.publish=published: {bs_guanghe}")
    print(f"  buyershow_posts.soutui=published : {bs_soutui}")
    print(f"  rpa_queue content_publish done   : {queue_done}")
    print("\n  如果这三个数差得远，说明「发布成功」被记在了不止一处，口径要按最大的那个取。")
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
