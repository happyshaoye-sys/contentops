# -*- coding: utf-8 -*-
"""分析素材大师 scene-plan / copy 的真实返回，反推它的规则。

背景（2026-12-08）：
    素材大师（app.petermiao1996.top）的 scene-plan 和 search-material/copy 是远程服务，
    拿不到源码。但中台把每次调用的返回都存进了库：
        buyershow_items.scenes  → [{zh, en, axes:{location,action,camera,light,person}}]
        buyershow_items.copies  → [{title, body, topics}]
    这里统计这些真实样本，就能看出它的轴取值空间、英文句式模板、标题钩子词库。

只读数据库（mode=ro），跑的时候中台可以正常出图，不会抢写锁，也不需要重启。

用法：
    python tools/material_plan_analyze.py            # 概览 + 分布 + 模板
    python tools/material_plan_analyze.py --sample 5  # 多看几条原始样本
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"
AXES = ("location", "action", "camera", "light", "person")


def load_json(value):
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def top(counter, limit=8):
    total = sum(counter.values()) or 1
    return [(key, count, count * 100.0 / total) for key, count in counter.most_common(limit)]


def main() -> int:
    parser = argparse.ArgumentParser(description="分析素材大师 scene-plan / copy 的真实返回")
    parser.add_argument("--sample", type=int, default=3, help="打印几条原始样本")
    args = parser.parse_args()

    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    rows = connection.execute(
        "SELECT run_id, product_id, scenes, copies FROM buyershow_items"
        " WHERE COALESCE(scenes,'')<>'' OR COALESCE(copies,'')<>''").fetchall()
    print(f"有规划数据的商品：{len(rows)} 个")

    scenes, copies = [], []
    for row in rows:
        for scene in load_json(row["scenes"]):
            if isinstance(scene, dict):
                scenes.append(scene)
        for copy in load_json(row["copies"]):
            if isinstance(copy, dict):
                copies.append(copy)
    print(f"场景样本 {len(scenes)} 条｜文案样本 {len(copies)} 条\n")

    # ---------------- 场景：轴取值分布
    print("=" * 60)
    print("一、场景轴取值分布（axes 字段）")
    print("=" * 60)
    for axis in AXES:
        counter = Counter()
        for scene in scenes:
            value = str((scene.get("axes") or {}).get(axis) or "").strip()
            if value:
                counter[value] = counter[value] + 1
        if not counter:
            print(f"\n{axis:<10} 无数据")
            continue
        print(f"\n{axis:<10} {len(counter)} 种取值")
        for key, count, pct in top(counter, 6):
            print(f"    {pct:5.1f}%  {count:>4}  {key[:60]}")

    # ---------------- 场景：英文句式模板
    print("\n" + "=" * 60)
    print("二、英文场景描述句式（按前 6 个词归纳）")
    print("=" * 60)
    heads = Counter()
    for scene in scenes:
        text = str(scene.get("en") or "").strip()
        if not text:
            continue
        words = re.findall(r"[A-Za-z']+", text)[:6]
        if words:
            heads[" ".join(words).lower()] = heads[" ".join(words).lower()] + 1
    for key, count, pct in top(heads, 10):
        print(f"    {pct:5.1f}%  {count:>4}  {key}")
    if not heads:
        print("    没有英文描述")

    # ---------------- 文案：标题 / 正文 / 话题
    print("\n" + "=" * 60)
    print("三、文案：标题长度与钩子")
    print("=" * 60)
    if copies:
        lengths = [len(str(c.get("title") or "")) for c in copies if c.get("title")]
        if lengths:
            print(f"    标题字数：最短 {min(lengths)}｜最长 {max(lengths)}"
                  f"｜平均 {sum(lengths) / len(lengths):.1f}")
        hooks = Counter()
        for copy in copies:
            title = str(copy.get("title") or "")
            if title:
                hook = re.split(r"[！!｜|，,。\s]", title)[0]
                if hook:
                    hooks[hook] = hooks[hook] + 1
        print(f"    常见钩子（{len(hooks)} 种）：")
        for key, count, pct in top(hooks, 10):
            print(f"    {pct:5.1f}%  {count:>4}  {key[:40]}")

        print("\n    正文句数分布：")
        sentences = Counter()
        for copy in copies:
            body = str(copy.get("body") or "")
            count = len([s for s in re.split(r"[。！!？?\n]", body) if s.strip()])
            sentences[count] = sentences[count] + 1
        for key, count, pct in sorted(sentences.items()):
            print(f"        {key} 句：{count} 条（{pct / max(1, len(copies)) * 100:.0f}%）")

        print("\n    话题标签池：")
        tags = Counter()
        for copy in copies:
            for tag in (copy.get("topics") or []):
                tags[str(tag)] = tags[str(tag)] + 1
        for key, count, pct in top(tags, 12):
            print(f"    {pct:5.1f}%  {count:>4}  {key}")
    else:
        print("    没有文案样本")

    # ---------------- 原始样本
    if args.sample:
        print("\n" + "=" * 60)
        print(f"四、原始样本（各取前 {args.sample} 条）")
        print("=" * 60)
        for scene in scenes[:args.sample]:
            print("\n[场景]")
            print(f"  zh : {str(scene.get('zh') or '')[:120]}")
            print(f"  en : {str(scene.get('en') or '')[:160]}")
            print(f"  axes: {json.dumps(scene.get('axes') or {}, ensure_ascii=False)[:200]}")
        for copy in copies[:args.sample]:
            print("\n[文案]")
            print(f"  title : {copy.get('title')}")
            print(f"  body  : {str(copy.get('body') or '')[:200]}")
            print(f"  topics: {copy.get('topics')}")

    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
