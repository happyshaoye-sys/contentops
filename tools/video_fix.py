# -*- coding: utf-8 -*-
"""视频仓库补丁工具：重置坑位状态 / 删除视频记录（页面没有这两个按钮）。

为什么需要它（2026-12-08）：
    坑位状态是「待核对(review)」时，页面勾选框是禁用的——这是**故意的**：
    执行端填完表单点了发布但没拿到回执，中台分不清到底发没发出去，
    贸然重发会造成平台上重复发布。所以 review 不在 RETRYABLE_TARGETS 里。
    （见 contentops/videos.py:27 `RETRYABLE_TARGETS`）

    正确流程是：先去平台人工确认 → 确认没发出去 → 再把它重置成 idle 重发。

用法：
    # 1) 先看：某商品或某视频的所有坑位状态
    python tools/video_fix.py --list 1100031641432
    python tools/video_fix.py --list vid-xxxxxx

    # 2) 确认平台没发出去后，把某个坑位重置成可发布（idle）
    python tools/video_fix.py --reset vid-xxxxxx --target main
    python tools/video_fix.py --reset vid-xxxxxx --target main --apply   # 真改

    # 3) 这条视频是废的/重复导入的，整条删掉（连同坑位记录）
    python tools/video_fix.py --delete vid-xxxxxx
    python tools/video_fix.py --delete vid-xxxxxx --apply

    # 4) 按商品批量重置（该商品所有 review 的坑位）
    python tools/video_fix.py --reset-product 1100031641432 --apply

默认全部是「只打印不改」，加 --apply 才真正写库。
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, videos  # noqa: E402

STATUS_LABEL = {
    "idle": "未发布", "queued": "已排队", "running": "执行中", "done": "已挂载",
    "submitted": "已提交", "review": "待核对", "occupied": "坑位已有视频",
    "checked": "已自检", "failed": "失败", "cancelled": "已取消", "unsupported": "未接入",
}


def _rows(connection, product_id="", video_id=""):
    sql = ("SELECT a.video_id, a.product_id, a.path, a.source, a.created_at,"
           " t.target, t.status, t.message, t.rpa_id"
           " FROM video_assets a LEFT JOIN video_targets t ON t.video_id=a.video_id")
    params = ()
    if video_id:
        sql += " WHERE a.video_id=?"
        params = (video_id,)
    elif product_id:
        sql += " WHERE a.product_id=?"
        params = (product_id,)
    sql += " ORDER BY a.created_at DESC, t.target"
    return connection.execute(sql, params).fetchall()


def show(connection, product_id="", video_id=""):
    rows = _rows(connection, product_id, video_id)
    if not rows:
        print("没找到记录")
        return
    current = None
    for row in rows:
        if row["video_id"] != current:
            current = row["video_id"]
            name = Path(str(row["path"] or "")).name or str(row["path"] or "")
            print(f"\n{row['video_id']}  商品={row['product_id'] or '—'}"
                  f"  来源={row['source']}  {row['created_at']}")
            print(f"  文件：{name}")
        status = str(row["status"] or "")
        label = STATUS_LABEL.get(status, status or "—")
        mark = " ← 待核对，需人工确认" if status == "review" else ""
        print(f"    {row['target']:<8} {label:<8} {str(row['message'] or '')[:50]}{mark}")


def main() -> int:
    parser = argparse.ArgumentParser(description="视频仓库：重置坑位 / 删除记录")
    parser.add_argument("--list", default="", metavar="商品ID或video_id", help="查看状态")
    parser.add_argument("--reset", default="", metavar="video_id")
    parser.add_argument("--reset-product", default="", metavar="商品ID")
    parser.add_argument("--target", default="", choices=["", "main", "soutui", "guanghe"])
    parser.add_argument("--delete", default="", metavar="video_id")
    parser.add_argument("--apply", action="store_true", help="真的写库（默认只预览）")
    args = parser.parse_args()

    with db.connect() as connection:
        videos.ensure_tables(connection)

        if args.list:
            key = str(args.list).strip()
            show(connection, product_id=key, video_id=key)
            return 0

        if args.delete:
            rows = _rows(connection, video_id=args.delete)
            if not rows:
                print(f"没有 {args.delete}")
                return 1
            print(f"将删除 video_assets 1 条 + video_targets {len(rows)} 条：")
            show(connection, video_id=args.delete)
            if args.apply:
                connection.execute("DELETE FROM video_targets WHERE video_id=?", (args.delete,))
                connection.execute("DELETE FROM video_assets WHERE video_id=?", (args.delete,))
                connection.commit()
                print("\n已删除（本地视频文件没动，只是从仓库登记里移除）")
            else:
                print("\n预览。加 --apply 真删除。")
            return 0

        targets = []
        if args.reset:
            targets = [(args.reset, args.target or "") ]
        elif args.reset_product:
            rows = _rows(connection, product_id=args.reset_product)
            targets = [(row["video_id"], row["target"]) for row in rows if row["status"] == "review"]
            if not targets:
                print(f"商品 {args.reset_product} 没有 review 状态的坑位")
                return 0
        else:
            parser.print_help()
            return 1

        changed = 0
        for video_id, target in targets:
            keys = [target] if target else list(videos.TARGETS)
            for key in keys:
                row = connection.execute(
                    "SELECT status, message FROM video_targets WHERE video_id=? AND target=?",
                    (video_id, key)).fetchone()
                if row is None:
                    print(f"   [跳过] {video_id} {key}：没有这条坑位记录")
                    continue
                before = str(row["status"] or "")
                print(f"   [{'重置' if args.apply else '待重置'}] {video_id} {key}："
                      f"{STATUS_LABEL.get(before, before)} → 未发布")
                if args.apply:
                    videos.set_target(connection, video_id, key, "idle", "", "人工确认未发出，重置后可重发")
                    changed += 1
        if args.apply:
            connection.commit()
            print(f"\n已重置 {changed} 个坑位。刷新「视频仓库」页面即可勾选重发。")
        else:
            print("\n预览。加 --apply 真重置。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
