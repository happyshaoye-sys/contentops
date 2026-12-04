"""未通过原因汇总：把回采到的平台驳回原因按商机/关键词归类，用来调匹配词表。

用法：
    python tools/opp_reject_report.py
"""

import io
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def main():
    connection = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT target_key, detail, updated_at FROM submissions ORDER BY updated_at DESC").fetchall()
    buckets = Counter()
    lines = []
    for row in rows:
        try:
            detail = json.loads(row["detail"] or "{}")
        except ValueError:
            continue
        reasons = detail.get("reject_reasons") or []
        if not reasons:
            continue
        lines.append(f"商机「{row['target_key']}」（{str(row['updated_at'])[:16]}）")
        for item in reasons[:10]:
            text = str(item.get("reason") or "")[:80]
            bucket = ("图片不符" if "图" in text else
                      "标题不符" if ("标题" in text or "词" in text) else
                      "类目不符" if "类目" in text else
                      "价格/销量" if ("价格" in text or "销量" in text) else
                      "其它")
            buckets[bucket] += 1
            lines.append(f"   - [{bucket}] {item.get('itemId')} {text}")
    print("\n".join(lines) if lines else
          "还没有回采到「未通过原因」。先跑一次「回查审核状态」（POST /api/submissions/sync-status），"
          "平台返回里带 reason 字段时才会写进 submissions.detail.reject_reasons。")
    if buckets:
        print()
        print("按原因归类：", "、".join(f"{key} {value} 条" for key, value in buckets.most_common()))
    (ROOT / "data" / "_reject_report.txt").write_text("\n".join(lines), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
