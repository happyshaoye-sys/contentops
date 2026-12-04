"""按「提报闸门」复盘历史提报：哪些会被保留、哪些会被跳过、省下多少额度。

用的是 `contentops/opp_gate.py` 的同一套规则（标题含核心品类词 + 同义词组 + 跨商机兜底断言），
和真正排队时走的逻辑一致，所以这个数字就是"改完之后会提交多少"。

用法：
    python tools/opp_gate_preflight.py
"""

import io
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import opp_gate  # noqa: E402


def main():
    connection = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    names, sets, titles = {}, {}, {}
    for row in connection.execute("select opportunity_id, target_key, matched_items from submissions"):
        oid = str(row["opportunity_id"] or "")
        key = str(row["target_key"] or "")
        if not key:
            continue
        names.setdefault(key, key)
        try:
            items = json.loads(row["matched_items"] or "[]")
        except ValueError:
            items = []
        buckets = sets.setdefault(key, set())
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "").isdigit():
                item_id = str(item["id"])
                buckets.add(item_id)
                titles.setdefault(item_id, str(item.get("title") or ""))

    dup = opp_gate.cross_duplicates({key: value for key, value in sets.items()}, names)
    dup_keys = {key for pair in dup for key in pair[:2]}
    lines = [f"台账商机 {len(sets)} 个；判定为「平台兜底列表」的商机 {len(dup_keys)} 个"
             "（不同品类却拿到同一批商品）"]
    for left, right, ratio, common in dup:
        lines.append(f"    {left} × {right}：{common} 件相同（{int(ratio * 100)}%）")
    lines.append("")
    keep_total = before_total = 0
    skipped, kept_rows = [], []
    for key, ids in sorted(sets.items()):
        products = [{"id": i, "title": titles.get(i, "")} for i in sorted(ids)]
        before_total += len(products)
        outcome = opp_gate.keep_items(key, products)
        if outcome["verdict"]["mode"] in ("style", "invalid") or not outcome["kept"]:
            tag = "兜底列表" if key in dup_keys else outcome["reason"]
            skipped.append(f"{key}（{tag}）")
            continue
        take = outcome["kept"][:3]
        keep_total += len(take)
        kept_rows.append(f"{key:<16} 候选 {len(products):>2} → 保留 {len(outcome['kept']):>2}，"
                         f"提报前 3 件：{'、'.join(str(t['title'])[:18] for t in take)}")
    lines.extend(kept_rows)
    lines.append("")
    lines.append(f"合计：原本会提交 {before_total} 件 → 现在提交 {keep_total} 件"
                 f"（省 {before_total - keep_total} 件，{100 - keep_total * 100 // max(before_total, 1)}%）")
    lines.append("被跳过的商机（" + str(len(skipped)) + " 个）：")
    for item in skipped:
        lines.append(f"    {item}")
    text = "\n".join(lines)
    print(text)
    (ROOT / "data" / "_opp_gate_preflight.txt").write_text(text, encoding="utf-8")
    print("\n明细写到 data/_opp_gate_preflight.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
