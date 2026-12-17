# -*- coding: utf-8 -*-
"""把「内容产出分层」里的每个数字拆到具体记录，解决"数字看得见、东西找不到"。

背景（2026-12-08 运营反馈）：
    总览看板上的 光合图文 57 / 搜推图文 166 / 图文待发布 386 / 需人工 39，
    在界面上找不到对应记录。原因有两个：
      1. 这些数字是**全历史累计**，不是某一天；
      2. 「生图中心」页只列最近 20 批（后端 list limit=20），更早的批次在页面上看不到。

用法：
    # 先看每个桶按批次/视频聚合的概况（最有用）
    python tools/funnel_list.py --summary

    # 再看某个桶的逐条明细
    python tools/funnel_list.py --bucket ready --limit 100
    python tools/funnel_list.py --bucket guanghe
    python tools/funnel_list.py --bucket soutui
    python tools/funnel_list.py --bucket attention
    python tools/funnel_list.py --bucket video
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

# 每个桶的取数条件（buyershow_posts）
POST_SQL = {
    "guanghe": "publish='published'",
    "soutui": "soutui_status='published'",
    "ready": ("status='generated'"
              " AND COALESCE(publish,'')<>'published'"
              " AND COALESCE(soutui_status,'')<>'published'"),
    "generating": "status IN ('new','submitted','generating')",
    "attention": ("soutui_status='slot_full' OR status='failed' OR publish='upload_failed'"),
}


def summary(connection):
    print("== 图文（buyershow_posts）按批次聚合")
    for bucket, where in POST_SQL.items():
        row = connection.execute(
            f"SELECT COUNT(*) AS n, COUNT(DISTINCT run_id) AS runs FROM buyershow_posts WHERE {where}"
        ).fetchone()
        print(f"\n  [{bucket}] 共 {row['n']} 篇，分布在 {row['runs']} 个批次")
        for detail in connection.execute(
                "SELECT run_id, COUNT(*) AS n, MIN(updated_at) AS first_at, MAX(updated_at) AS last_at"
                f" FROM buyershow_posts WHERE {where} GROUP BY run_id"
                " ORDER BY n DESC LIMIT 10"):
            print(f"      {detail['run_id']}  {detail['n']:>4} 篇"
                  f"  {str(detail['first_at'] or '')[:16]} → {str(detail['last_at'] or '')[:16]}")

    print("\n== 视频（video_assets / video_targets）")
    total_videos = connection.execute("SELECT COUNT(*) FROM video_assets").fetchone()[0]
    print(f"  视频仓库共 {total_videos} 条")
    for target in ("main", "soutui", "guanghe"):
        row = connection.execute(
            "SELECT COUNT(*) FROM video_targets WHERE target=? AND status IN ('submitted','done','occupied')",
            (target,)).fetchone()
        print(f"      {target:<8} 已发 {row[0]} 条")
    backlog = connection.execute(
        "SELECT COUNT(*) FROM video_assets a WHERE NOT EXISTS ("
        " SELECT 1 FROM video_targets t WHERE t.video_id=a.video_id"
        " AND t.status IN ('submitted','done','occupied'))").fetchone()[0]
    review = connection.execute(
        "SELECT COUNT(DISTINCT video_id) FROM video_targets WHERE status IN ('review','failed')").fetchone()[0]
    print(f"      三个坑位都没发：{backlog} 条｜待核对/失败：{review} 条")


def detail(connection, bucket, limit):
    if bucket == "video":
        print(f"== 视频：三个坑位都没发的（最多 {limit} 条）")
        for row in connection.execute(
                "SELECT a.video_id, a.product_id, a.path, a.created_at FROM video_assets a"
                " WHERE NOT EXISTS (SELECT 1 FROM video_targets t WHERE t.video_id=a.video_id"
                " AND t.status IN ('submitted','done','occupied'))"
                " ORDER BY a.created_at DESC LIMIT ?", (limit,)):
            print(f"   {row['video_id']}  商品={row['product_id'] or '—'}"
                  f"  {Path(str(row['path'] or '')).name}  {str(row['created_at'] or '')[:16]}")
        return

    where = POST_SQL.get(bucket)
    if not where:
        print(f"未知 bucket：{bucket}（可用：{', '.join(list(POST_SQL) + ['video'])}）")
        return
    print(f"== 图文 [{bucket}] 明细（最多 {limit} 篇）")
    rows = connection.execute(
        "SELECT run_id, product_id, idx, status, publish, soutui_status, error, updated_at"
        f" FROM buyershow_posts WHERE {where} ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
    for row in rows:
        print(f"   {row['run_id']}  商品{row['product_id']} 第{row['idx']}篇"
              f"  status={row['status']} publish={row['publish']} soutui={row['soutui_status']}"
              f"  {str(row['updated_at'] or '')[:16]}"
              f"  {(row['error'] or '')[:40]}")
    print(f"   共 {connection.execute(f'SELECT COUNT(*) FROM buyershow_posts WHERE {where}').fetchone()[0]} 篇")


def main() -> int:
    parser = argparse.ArgumentParser(description="内容产出分层：把数字拆到具体记录")
    parser.add_argument("--summary", action="store_true", help="按批次聚合概况（推荐先跑这个）")
    parser.add_argument("--bucket", default="", help="guanghe/soutui/ready/generating/attention/video")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    with db.connect() as connection:
        if args.bucket:
            detail(connection, args.bucket, args.limit)
        else:
            summary(connection)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
