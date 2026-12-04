"""读取探针回执：默认取最近一次 probe_links，可传 rpa_id 前缀。

用法：
  python tools/probe_result.py                 # 最近一次页面结构探针
  python tools/probe_result.py 67aa71d8        # 指定 rpa_id 前缀
  python tools/probe_result.py --raw           # 连 facts 之外的原始字段一起打
"""

import argparse
import json
import sqlite3
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("rpa_id", nargs="?", default="")
    parser.add_argument("--action", default="probe_links")
    parser.add_argument("--raw", action="store_true")
    parser.add_argument("--rows", action="store_true")
    args = parser.parse_args()

    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    if args.rpa_id:
        row = connection.execute(
            "SELECT * FROM rpa_queue WHERE rpa_id LIKE ? ORDER BY updated_at DESC LIMIT 1",
            (args.rpa_id + "%",)).fetchone()
    else:
        row = connection.execute(
            "SELECT * FROM rpa_queue WHERE action=? ORDER BY updated_at DESC LIMIT 1",
            (args.action,)).fetchone()
    if not row:
        print("没有找到探针回执")
        return 1
    print("rpa_id:", row["rpa_id"], "status:", row["status"], "at:", row["updated_at"])
    result = json.loads(row["result"] or "{}")
    print("message:", str(result.get("message") or "")[:800])
    if args.raw:
        print(json.dumps(result, ensure_ascii=False, indent=1)[:8000])
        return 0
    facts = result.get("facts") or {}
    print("facts keys:", list(facts.keys()))
    print("url:", facts.get("url"))
    print("title:", facts.get("title"))
    print("viewport:", facts.get("viewport"))
    print("click:", facts.get("click"))
    print("click_point:", facts.get("click_point"), "ok:", facts.get("click_point_ok"))
    if facts.get("fileInputs"):
        print("file inputs:")
        for item in facts["fileInputs"]:
            print("   ", item)
    if args.rows:
        for index, row_dump in enumerate(facts.get("rows") or []):
            print(f"row {index}: {row_dump.get('row')}")
            for cell in row_dump.get("cells") or []:
                print(f"    [{cell['x']},{cell['y']}] {cell['w']}x{cell['h']} {cell['text']!r} {cell['cls']}")
                for node in cell.get("inner") or []:
                    print(f"        inner [{node['x']},{node['y']}] {node['tag']} {node['cls']}")
    clickable = facts.get("clickable") or []
    print(f"clickable ({len(clickable)}):")
    for item in clickable[:60]:
        print(f"    [{item['x']},{item['y']}] {item['tag']} {item['text']!r} {item['cls']}")
    print("body sample:", str(facts.get("bodySample") or "")[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
