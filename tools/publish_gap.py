# -*- coding: utf-8 -*-
"""查「发布回写」的缺口：本地记了多少、平台说多少、作品 ID 覆盖多少。

背景（2026-12-08）：
    光合作品列表显示 12-07~12-08 两天发了 61 条，
    但本地 buyershow_posts.publish='published' 全历史只有 57 条。
    怀疑发布成功后状态没写回库（作品 ID 也可能没记），导致所有统计都偏低。

这个脚本只读，用来量化缺口到底有多大。

用法：
    python tools/publish_gap.py
"""
from __future__ import annotations

import io
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"


def main() -> int:
    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    def one(sql, params=()):
        try:
            return connection.execute(sql, params).fetchone()[0]
        except sqlite3.OperationalError as error:
            print(f"  （查询失败：{error}）")
            return 0

    print("== 光合发布回写缺口 ==")
    total = one("SELECT COUNT(*) FROM buyershow_posts")
    generated = one("SELECT COUNT(*) FROM buyershow_posts WHERE status='generated'")
    published = one("SELECT COUNT(*) FROM buyershow_posts WHERE publish='published'")
    has_work_id = one("SELECT COUNT(*) FROM buyershow_posts WHERE COALESCE(guanghe_work_id,'')<>''")
    published_with_id = one(
        "SELECT COUNT(*) FROM buyershow_posts WHERE publish='published'"
        " AND COALESCE(guanghe_work_id,'')<>''")
    published_no_id = published - published_with_id

    print(f"  篇总数                 : {total}")
    print(f"  已出图(status=generated): {generated}")
    print(f"  标记已发光合           : {published}")
    print(f"  有作品 ID              : {has_work_id}")
    print(f"  已发布且有作品 ID      : {published_with_id}")
    print(f"  已发布但**没有**作品 ID: {published_no_id}  ← 这些无法回采核对")

    print("\n== 执行端实际跑成功的次数（对照用） ==")
    for action in ("content_publish", "soutui_image", "soutui_video", "attach_basic_video"):
        done = one("SELECT COUNT(*) FROM rpa_queue WHERE action=? AND status='done'", (action,))
        failed = one("SELECT COUNT(*) FROM rpa_queue WHERE action=? AND status='failed'", (action,))
        print(f"  {action:<20} done={done:<6} failed={failed}")

    print("\n== 判断 ==")
    print("  若「标记已发光合」远小于 content_publish done → 发布成功但状态没写回")
    print("  若「已发布但没有作品 ID」很多 → 光合作品无法按 ID 回采，只能靠平台侧对账")

    print("\n== 最近 10 条已发布的篇（看时间分布） ==")
    for row in connection.execute(
            "SELECT run_id, product_id, idx, guanghe_work_id, publish, soutui_status, updated_at"
            " FROM buyershow_posts WHERE publish='published'"
            " ORDER BY updated_at DESC LIMIT 10"):
        print(f"  {str(row['updated_at'] or '')[:16]}  商品{row['product_id']} 第{row['idx']}篇"
              f"  work_id={row['guanghe_work_id'] or '(空)'}")
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
