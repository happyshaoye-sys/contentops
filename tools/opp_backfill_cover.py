"""把「读取清单」回执里的商机图样（tfPics/cover）回填进台账 detail。

为什么需要：`opportunity_api_discover` 的回执存进 rpa_queue 时会被截断（12KB），
但 cover 出现在每个商机条目的前部，截断前的那些条目是完整的 —— 这里从回执里抠出来回填，
省得为了拿图再跑一次浏览器。

用法：
    python tools/opp_backfill_cover.py            # 找最近一条带 cover 的读取回执回填
    python tools/opp_backfill_cover.py --dry      # 只看能抠出多少
"""

import io
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATTERN = re.compile(
    r'"opportunity_id":\s*"(\d+)".{0,400}?"cover":\s*"([^"]+)"', re.S)
DESC = re.compile(r'"desc":\s*"((?:[^"\\]|\\.)*)"')


def main():
    dry = "--dry" in sys.argv
    connection = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT rpa_id, created_at, result FROM rpa_queue"
        " WHERE action IN ('opportunity_api_discover','opportunity_discover')"
        "   AND status='done' AND result LIKE '%cover%'"
        " ORDER BY created_at DESC LIMIT 5").fetchall()
    if not rows:
        print("没有带 cover 的读取回执（需要扩展 3.78.0+ 跑过一次「读取清单」）")
        return 1
    found = {}
    for row in rows:
        text = row["result"] or ""
        for opportunity_id, cover in PATTERN.findall(text):
            found.setdefault(opportunity_id, {"cover": cover,
                                              "from": row["rpa_id"][:8]})
    print(f"回执里抠到 {len(found)} 个商机的图样")
    updated = 0
    for opportunity_id, info in found.items():
        submissions = connection.execute(
            "SELECT submission_id, target_key FROM submissions WHERE opportunity_id=?",
            (opportunity_id,)).fetchall()
        for row in submissions:
            print(f"  {opportunity_id} {row['target_key'][:24]:<26} ← {info['cover'][:70]}")
            if dry:
                continue
            connection.execute(
                "UPDATE submissions SET detail=json_set(COALESCE(NULLIF(detail,''),'{}'),"
                " '$.cover', ?), updated_at=datetime('now') WHERE submission_id=?",
                (info["cover"], row["submission_id"]))
            updated += 1
    if not dry:
        connection.commit()
        print(f"已回填 {updated} 条 detail.cover")
    missing = connection.execute(
        "SELECT COUNT(*) FROM submissions WHERE json_extract(detail,'$.cover') IS NULL").fetchone()[0]
    print(f"台账里还没 cover 的商机：{missing} 条（下次读取清单会自动带上）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
