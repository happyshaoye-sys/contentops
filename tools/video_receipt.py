# -*- coding: utf-8 -*-
"""查「光合视频」等坑位的执行回执，看里面有没有可用于回写的作品 ID / 链接。

背景（2026-12-09）：
    视频仓库里「光合视频」一直显示「已提交」，到不了「已发布」。
    原因是 _target_info() 只把回执里的 submitted/state 映射成状态，
    没有后续回采。要做回写，前提是回执里能拿到**作品 ID 或作品链接**。

这个脚本只读，把 video_targets 关联的 rpa_queue.result 原样打出来，
并自动找像作品 ID 的字段，判断回写可行性。

用法：
    python tools/video_receipt.py                 # 最近 10 条光合视频回执
    python tools/video_receipt.py --target main --limit 20
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = Path(__file__).resolve().parents[1] / "data" / "jobs.sqlite3"

# 可能是作品 ID 的键名（不同动作的命名不一样，宁多勿少）
ID_KEYS = ("work_id", "workId", "workid", "article_id", "articleId", "content_id",
           "contentId", "item_id", "itemId", "id", "pid", "url", "link", "href")
ID_PATTERN = re.compile(r"\b(\d{12,20})\b")


def main() -> int:
    parser = argparse.ArgumentParser(description="查看视频坑位的执行回执")
    parser.add_argument("--target", default="guanghe", choices=["main", "soutui", "guanghe"])
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row

    rows = connection.execute(
        "SELECT t.video_id, t.target, t.status, t.message, t.rpa_id, q.result, q.payload"
        " FROM video_targets t LEFT JOIN rpa_queue q ON q.rpa_id=t.rpa_id"
        " WHERE t.target=? ORDER BY t.updated_at DESC LIMIT ?",
        (args.target, args.limit)).fetchall()

    print(f"== {args.target} 最近 {len(rows)} 条回执\n")
    found_ids = 0
    for row in rows:
        print(f"--- video={row['video_id']}  status={row['status']}  rpa={row['rpa_id'] or '-'}")
        print(f"    message: {str(row['message'] or '')[:80]}")
        raw = row["result"] or ""
        if not raw:
            print("    result: （空）")
            continue
        try:
            receipt = json.loads(raw)
        except ValueError:
            print(f"    result（非 JSON）: {raw[:160]}")
            continue
        facts = receipt.get("facts") if isinstance(receipt.get("facts"), dict) else {}
        print(f"    state: {receipt.get('state')}")
        print(f"    facts 键: {list(facts.keys())[:12]}")
        # 找可能的作品 ID
        hits = {}
        for container_name, container in (("receipt", receipt), ("facts", facts)):
            if not isinstance(container, dict):
                continue
            for key in ID_KEYS:
                value = container.get(key)
                if value not in (None, ""):
                    hits[f"{container_name}.{key}"] = str(value)[:80]
        text = json.dumps(receipt, ensure_ascii=False)
        for match in ID_PATTERN.findall(text)[:5]:
            hits.setdefault("长数字", match)
        if hits:
            found_ids += 1
            print(f"    ★ 可能的作品标识: {hits}")
        else:
            print("    ✗ 未发现作品 ID / 链接")

    print(f"\n== 结论：{found_ids}/{len(rows)} 条回执里能找到可能的作品标识")
    if found_ids:
        print("   → 有戏，可以按作品 ID 回采（复用 guanghe_work_status 动作）")
    else:
        print("   → 回执里没有作品 ID，无法按 ID 回采；")
        print("     只能靠扩展读「光合作品列表」按标题/时间匹配，或在发布时补抓 ID")
    connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
