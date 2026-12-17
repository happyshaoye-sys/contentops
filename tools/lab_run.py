# -*- coding: utf-8 -*-
"""生图实验台命令行：开一组参考图对照，或只看进度。

用法：
    python tools/lab_run.py 1100641886875 --strategies face,twostep,t2i --count 1
    python tools/lab_run.py 1100641886875 --dry                 # 只排场景，不花积分
    python tools/lab_run.py --watch                             # 只看最近进度
    python tools/lab_run.py 1100641886875 --refs-ref 2          # 第 2 张主图当「无人物参考图」

结论（2026-12-04 实测，商品 1100641886875）：
    face     → 外模脸（参考图那个模特被照抄）
    twostep  → 中模脸 + 商品还原正常   ← 正解
    t2i      → 中模脸，但商品款式丢了（没参考约束）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:18765"


def _key() -> str:
    return (ROOT / "data" / "api.key").read_text(encoding="utf-8").strip()


def call(path: str, payload=None):
    req = urllib.request.Request(
        BASE + path,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Contentops-Key": _key()},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise SystemExit(f"[接口报错 {error.code}] "
                         f"{error.read().decode('utf-8', 'replace')[:300]}") from None


def show(runs: list[dict]) -> bool:
    """打印一轮状态；返回是否还有在跑的。"""
    busy = False
    for row in runs:
        if row["status"] == "dry":
            continue
        images = len([item for item in row["images"] if item["exists"]])
        print(f"  {row['run_id']} {row['strategy']:8s} {row['status']:8s} 图={images} "
              f"积分={row['points']} {str(row['error'] or '')[:60]}")
        if row["status"] in ("queued", "running"):
            busy = True
    return busy


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("product_id", nargs="?", default="")
    parser.add_argument("--strategies", default="face,noface,twostep,t2i")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--title", default="")
    parser.add_argument("--shop", default="")
    parser.add_argument("--refs-ref", type=int, default=0, help="用第几张主图当「无人物参考图」（1 起）")
    parser.add_argument("--face-mode", default="face",
                        choices=["face", "nohead", "mask", "sticker", "doodle"],
                        help="脸怎么处理：face 露脸 / nohead 无头风 / mask 口罩 / sticker 卡通贴纸遮脸 / doodle 浅色涂鸦涂脸")
    parser.add_argument("--dry", action="store_true")
    parser.add_argument("--no-wait", action="store_true", help="只开跑，不在这里等结果")
    parser.add_argument("--watch", action="store_true", help="只看进度，不开新的实验")
    args = parser.parse_args()

    if not args.watch:
        if not args.product_id.isdigit():
            raise SystemExit("需要数字商品 ID")
        strategies = [item.strip() for item in args.strategies.split(",") if item.strip()]
        refs = {}
        if "noface" in strategies:
            info = call(f"/api/image-lab/refs?product_id={args.product_id}&shop={args.shop}")
            rows = [row for row in info.get("refs") or [] if row.get("exists")]
            index = max(0, args.refs_ref - 1)
            if index >= len(rows):
                raise SystemExit(f"这个商品只有 {len(rows)} 张主图，--refs-ref 超了")
            refs = {"noface": {"path": rows[index]["path"]}}
            print(f"无人物参考图：第 {index + 1} 张 {rows[index]['path']}")
        started = call("/api/image-lab/start", {
            "product_id": args.product_id, "strategies": strategies, "count": args.count,
            "title": args.title, "shop": args.shop, "refs": refs, "dry_run": args.dry,
            "face_mode": args.face_mode,
        })
        for row in started.get("runs") or []:
            print(f"已开跑 {row['strategy']:8s} {row['run_id']}｜脸={row.get('face_mode')}"
                  f"｜{row['ref_note']}｜场景：{row.get('scene') or ''}")
        if args.no_wait:
            return

    deadline = time.time() + 1200
    while time.time() < deadline:
        runs = call("/api/image-lab/runs?limit=20").get("runs") or []
        print(time.strftime("%H:%M:%S"))
        if not show(runs):
            print("— 全部结束 —")
            for row in runs:
                if row["status"] == "dry":
                    continue
                for item in row["images"]:
                    print(f"  {row['strategy']:8s} {item['path']}")
                for post in row["posts"]:
                    if post.get("intermediate"):
                        print(f"  {row['strategy']:8s} 中间产物 {post['intermediate']}")
            return
        time.sleep(20)
    print("超时退出（任务可能还在跑，再跑一次 --watch 看）")


if __name__ == "__main__":
    main()
