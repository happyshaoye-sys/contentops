"""商机匹配预检：拿历史上的提报记录算一遍「该提报 / 不该提报」。

用法：
    python tools/opp_preflight.py                 # 复盘全部历史提报（不写库）
    python tools/opp_preflight.py --limit 20      # 只看最近 20 个商机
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
        "SELECT target_key, matched_items, status, opportunity_id, created_at"
        " FROM submissions ORDER BY created_at DESC").fetchall()
    seen = set()
    lines = []
    stats = {"opps": 0, "auto": 0, "review": 0, "rejected": 0, "style_only": 0,
             "would_submit_before": 0}
    for row in rows:
        key = str(row["target_key"] or "")
        if not key or key in seen:
            continue
        if limit and stats["opps"] >= limit:
            break
        seen.add(key)
        try:
            items = json.loads(row["matched_items"] or "[]")
        except ValueError:
            items = []
        products = [{"id": str(item.get("id")), "title": str(item.get("title") or "")}
                    for item in items if isinstance(item, dict) and str(item.get("id") or "").isdigit()]
        if not products:
            continue
        opportunity = opp_match.parse_opportunity(key)
        result = opp_match.rank(opportunity, products, limit=3)
        stats["opps"] += 1
        stats["would_submit_before"] += len(products)
        stats["auto"] += len(result["auto"])
        stats["review"] += len(result["review"])
        stats["rejected"] += result["rejected"]
        if result["style_only"]:
            stats["style_only"] += 1
        head = (f"商机「{key}」（{row['opportunity_id']}，历史提报 {len(products)} 条）"
                f" → 核心品类「{opportunity['core'] or '无'}」"
                + (f"｜条件 {','.join(opportunity['attrs'])}" if opportunity["attrs"] else ""))
        lines.append(head)
        if result["style_only"]:
            lines.append("   ⚠️ 只有风格词 → 不自动提报（走图像/人工）")
        for product in result["auto"]:
            lines.append(f"   ✅ {product['score']:>3} 分 {product['id']} {product['title'][:38]}"
                         f"｜{','.join(product['reasons'])[:60]}")
        for product in result["review"]:
            lines.append(f"   ⚠️ {product['score']:>3} 分待确认 {product['id']} {product['title'][:34]}")
        if not result["auto"] and not result["review"]:
            sample = products[0]
            why = opp_match.score(opportunity, sample["title"])
            lines.append(f"   ❌ 全部不合格，例：{sample['title'][:34]}"
                         f"｜{'；'.join(why['blocks'])[:80]}")
    text = "\n".join(lines)
    print(text)
    print()
    print("=" * 60)
    print(f"复盘 {stats['opps']} 个商机：历史会提报 {stats['would_submit_before']} 条"
          f"（每商机最多 50 条）")
    print(f"按新规则：直接提报 {stats['auto']} 条 / 待确认 {stats['review']} 条 /"
          f" 直接排除 {stats['rejected']} 条｜风格型商机 {stats['style_only']} 个")
    (ROOT / "data" / "_opp_preflight.txt").write_text(text, encoding="utf-8")
    print("明细写到", ROOT / "data" / "_opp_preflight.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
