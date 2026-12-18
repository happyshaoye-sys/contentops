"""汇总一条 page_mtop 回执里 item.list 的标签/坑位情况（只读）。

用法：python tools/page_mtop_summary.py <rpa_id>
"""
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contentops import db  # noqa: E402

rpa_id = sys.argv[1]
with sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True) as c:
    row = c.execute("SELECT result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
parsed = json.loads((json.loads(row[0] or "{}").get("facts") or {}).get("response") or "{}")
model = ((parsed.get("data") or {}).get("model") or {})
items = model.get("data") or []
print("totalCount:", model.get("totalCount"), "| pageCount:", model.get("pageCount"),
      "| pageIndex:", model.get("pageIndex"), "| pageSize:", model.get("pageSize"),
      "| hasNext:", model.get("hasNext"), "| 本页商品数:", len(items))
cates = Counter()
tags = Counter()
for item in items:
    for code in item.get("itemCateList") or []:
        cates[code] += 1
    for tag in item.get("itemTags") or []:
        tags[tag.get("code") or tag.get("topLevelCode")] += 1
print("itemCateList 分布:", dict(cates))
print("itemTags 分布:", dict(tags))
print("有空位的商品:", sum(1 for item in items if (item.get("maxSlotLimit") or 0) - (item.get("selfContentCount") or 0) > 0))
print("recommendItem/upShelf:", Counter(f"{item.get('recommendItem')}/{item.get('upShelf')}" for item in items))
print("-" * 70)
for item in items[:12]:
    free = (item.get("maxSlotLimit") or 0) - (item.get("selfContentCount") or 0)
    print(f"  {item.get('itemId')} 空位{free:>2} 已用{item.get('selfContentCount')}/{item.get('maxSlotLimit')}"
          f" 优质{item.get('highQualitySelfCount')} 标签={item.get('itemCateList')}"
          f" tags={[t.get('code') for t in (item.get('itemTags') or [])]}")
