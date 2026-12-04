"""风格型商机的「待确认候选」预演：这类商机没法按标题提报，看看能给候选多少。

用法：
    python tools/opp_style_preflight.py
    python tools/opp_style_preflight.py --limit 10     # 只看前 10 个
"""

import io
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import opp_match  # noqa: E402


def main():
    limit = 0
    for index, item in enumerate(sys.argv):
        if item == "--limit" and index + 1 < len(sys.argv):
            limit = int(sys.argv[index + 1])
    connection = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT target_key, matched_items FROM submissions ORDER BY created_at DESC").fetchall()

    # 商品池：所有历史配对过的商品（去重），用来给风格型商机挑候选
    pool = {}
    for row in rows:
        try:
            items = json.loads(row["matched_items"] or "[]")
        except ValueError:
            continue
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "").isdigit():
                pool[str(item["id"])] = {"id": str(item["id"]),
                                        "title": str(item.get("title") or "")}
    products = list(pool.values())

    seen, lines = set(), []
    got = 0
    total = 0
    for row in rows:
        key = str(row["target_key"] or "")
        if not key or key in seen:
            continue
        seen.add(key)
        parsed = opp_match.parse_opportunity(key)
        if parsed["mode"] not in ("style", "invalid"):
            continue
        if parsed["mode"] == "invalid":
            lines.append(f"「{key}」→ 台账里是商品 ID，不是商机（跳过）")
            continue
        total += 1
        if limit and total > limit:
            break
        profile = opp_match.style_profile(key)
        suggestions = opp_match.suggest_style(key, products, limit=3)
        if suggestions:
            got += 1
        lines.append(f"商机「{key}」→ 风格标签："
                     + ("、".join(f"{row['label']}({'/'.join(row['want'][:4])}…)"
                                  for row in profile) or "没命中标签")
                     + f"｜候选 {len(suggestions)} 个")
        for item in suggestions:
            lines.append(f"    📌 {item['score']:>3} 分 {item['id']} {item['title'][:40]}"
                         f"｜{item['reason']}")
    print("\n".join(lines))
    print()
    print("=" * 60)
    print(f"风格型商机 {total} 个，其中 {got} 个能给待确认候选（{got * 100 // max(total, 1)}%）；"
          f"商品池 {len(products)} 个")
    print("这些候选**不自动提报**，运营在台账里挑一条再点「提报」即可。")
    (ROOT / "data" / "_opp_style_preflight.txt").write_text("\n".join(lines), encoding="utf-8")
    print("明细写到", ROOT / "data" / "_opp_style_preflight.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
