# -*- coding: utf-8 -*-
"""单独探测素材大师的 scene-plan 快不快（不建单、不出图、不扣积分）。

背景（2026-12-09）：
    中台因为 scene-plan 超时（60s）把 SQLite 写锁攥住，导致整体卡死。
    但「/api/me 能秒回」只证明服务活着，证明不了这个重接口的性能。
    这个脚本直接拿真实商品调一次 scene_plan，量出耗时，用来判断：
        · 素材大师整体变慢了？
        · 还是只有某些商品慢？
        · 还是并发太多被限流？

不扣积分的原因：扣点发生在 /api/buyer-show/grid4（建单出图），
scene-plan 只是规划场景，不产生图片、不计费。

用法：
    python tools/probe_plan.py                    # 用最近的商品测 1 次
    python tools/probe_plan.py 977209767918       # 指定商品
    python tools/probe_plan.py 977209767918 -n 3  # 连测 3 次看稳定性
"""
from __future__ import annotations

import argparse
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, buyershow_client as client, db  # noqa: E402


def pick_item(connection, product_id=""):
    """挑一条有 input_oss_key 的商品记录（没有就返回 None）。"""
    sql = ("SELECT product_id, input_oss_key FROM buyershow_items"
           " WHERE COALESCE(input_oss_key,'')<>''")
    params = ()
    if product_id:
        sql += " AND product_id=?"
        params = (str(product_id),)
    sql += " ORDER BY updated_at DESC LIMIT 1"
    return connection.execute(sql, params).fetchone()


def main() -> int:
    parser = argparse.ArgumentParser(description="探测素材大师 scene-plan 的性能")
    parser.add_argument("product_id", nargs="?", default="")
    parser.add_argument("-n", "--repeat", type=int, default=1, help="连测几次")
    args = parser.parse_args()

    with db.connect() as connection:
        origin, token = buyershow._origin_token(connection)
        if not token:
            print("没有平台 token：先在中台点「读平台 token」")
            return 1
        print(f"接口地址：{origin}")
        item = pick_item(connection, args.product_id)
        if item is None:
            print(f"找不到有主图 key 的商品记录{('：' + args.product_id) if args.product_id else ''}")
            print("（buyershow_items.input_oss_key 为空，说明还没建过批次）")
            return 1
        product_id = str(item["product_id"])
        key = str(item["input_oss_key"])
        print(f"测试商品：{product_id}")
        print(f"主图 key：{key[:40]}…\n")

    ok = fail = 0
    times = []
    for index in range(1, max(1, args.repeat) + 1):
        print(f"--- 第 {index} 次 ---")
        started = time.time()
        try:
            result = client.scene_plan(origin, token, key, product_id, count=4,
                                       style="product", run_id="probe")
            elapsed = time.time() - started
            times.append(elapsed)
            ok += 1
            scenes = result.get("scenes") or []
            print(f"   ✅ 成功，耗时 {elapsed:.1f} 秒，拿到 {len(scenes)} 条场景")
            if scenes:
                print(f"   例：{str(scenes[0].get('zh') or '')[:80]}")
        except client.PlatformError as error:
            elapsed = time.time() - started
            times.append(elapsed)
            fail += 1
            print(f"   ❌ 失败，耗时 {elapsed:.1f} 秒")
            print(f"      code={getattr(error, 'code', '')} retryable={getattr(error, 'retryable', '')}")
            print(f"      信息：{str(error)[:160]}")

    print(f"\n== 汇总：成功 {ok}｜失败 {fail}")
    if times:
        print(f"   耗时 最快 {min(times):.1f}s｜最慢 {max(times):.1f}s"
              f"｜平均 {sum(times) / len(times):.1f}s")
        if min(times) < 5:
            print("   → 有很快的成功，说明接口本身没问题，之前超时可能是并发/特定商品")
        elif max(times) >= 55:
            print("   → 普遍接近 60 秒，说明素材大师整体很慢或正被限流")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
