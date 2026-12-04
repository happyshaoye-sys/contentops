"""我自己用的联调脚本：触发一个商机 RPA 任务并等它结束，把结果打印出来。

用法：
  D:\\python\\python.exe tools\\run_job.py api-discover
  D:\\python\\python.exe tools\\run_job.py api-probe
  D:\\python\\python.exe tools\\run_job.py discover
  D:\\python\\python.exe tools\\run_job.py submit --limit 1
"""

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
SHOP = "basichouse_jituan"
UA = {"Content-Type": "application/json; charset=utf-8"}


def call(path, method="GET", body=None, timeout=60):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method, headers=UA)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def db():
    connection = sqlite3.connect(r"data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    return connection


def latest_job(connection, action):
    return connection.execute(
        "SELECT rpa_id, status, claimed_by, created_at, updated_at, result FROM rpa_queue"
        " WHERE action=? ORDER BY created_at DESC LIMIT 1", (action,)).fetchone()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["api-discover", "api-probe", "api-explore", "discover", "submit", "record"])
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--max-cards", type=int, default=12)
    parser.add_argument("--wait", type=int, default=180)
    parser.add_argument("--calls", default="", help="接口探索用的 JSON 文件路径")
    args = parser.parse_args()

    status, info = call("/api/rpa/info")
    rpa = info.get("rpa") or {}
    expected = info.get("expected_version")
    print(f"中台健康：{status}，执行端在线={rpa.get('online')} 当前版本={rpa.get('version') or '未知'} "
          f"需要≥{expected}")
    if not rpa.get("online"):
        print("执行端不在线：请确认集团店浏览器里扩展已启用并已领取任务。")
        return 1
    if str(rpa.get("version") or "") < str(expected or ""):
        print(f"版本过旧：执行端 {rpa.get('version')} < {expected}，请在 chrome://extensions 刷新扩展后重试。")
        return 1

    if args.kind == "api-discover":
        status, created = call("/api/submissions/api-discover", "POST",
                               {"shop": SHOP, "max_cards": args.max_cards, "read_products": True})
        action = "opportunity_api_discover"
    elif args.kind == "api-probe":
        status, created = call("/api/submissions/api-probe", "POST", {"shop": SHOP})
        action = "opportunity_api_probe"
    elif args.kind == "api-explore":
        with open(args.calls, encoding="utf-8") as handle:
            calls = json.load(handle)
        status, created = call("/api/submissions/api-explore", "POST",
                               {"shop": SHOP, "calls": calls, "timeout": 15})
        action = "opportunity_api_explore"
    elif args.kind == "discover":
        status, created = call("/api/submissions/discover", "POST",
                               {"shop": SHOP, "pages": 1, "read_products": True, "sort_by": "需求热度"})
        action = "opportunity_discover"
    elif args.kind == "record":
        status, created = call("/api/submissions/record", "POST", {"shop": SHOP, "seconds": 30})
        action = "opportunity_record"
    else:
        status, created = call("/api/submissions/submit", "POST",
                               {"shop": SHOP, "module": "opportunity", "limit": args.limit})
        action = "opportunity_api_submit"
    print(f"入队：HTTP {status} · {created.get('message') or created.get('error')}")
    if status != 200:
        return 1

    job_id = created.get("probe_id")
    deadline = time.time() + args.wait
    row = None
    while time.time() < deadline:
        time.sleep(3)
        with db() as connection:
            if job_id:
                row = connection.execute(
                    "SELECT rpa_id, status, claimed_by, created_at, updated_at, result FROM rpa_queue"
                    " WHERE rpa_id=?", (job_id,)).fetchone()
            else:
                row = latest_job(connection, action)
            if row and row["status"] in ("done", "failed"):
                break
            print(f"  …等待中（{row['status'] if row else '无记录'}）")
    if not row:
        print("超时没有记录")
        return 1
    print(f"\n任务 {row['rpa_id']} 状态={row['status']} claimed_by={row['claimed_by']} "
          f"{row['created_at']} -> {row['updated_at']}")
    try:
        payload = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        payload = {}
    print("message:", payload.get("message"))
    facts = payload.get("facts") or {}
    if facts:
        print("facts keys:", sorted(facts.keys()))
        results = facts.get("results")
        if isinstance(results, list):
            print(f"探索结果 {len(results)} 条：")
            for entry in results:
                print(f"  [{entry.get('label')}] via={entry.get('via')} ok={entry.get('ok')} "
                      f"ret={str(entry.get('ret'))[:90]}")
                if entry.get("keys"):
                    print(f"      keys={entry.get('keys')}  sample={str(entry.get('sample'))[:220]}")
        for key in ("api", "tried", "log", "total", "source", "sdk", "apis"):
            if key in facts:
                value = facts[key]
                if isinstance(value, list) and len(value) > 6:
                    value = value[:6]
                print(f"  {key} = {json.dumps(value, ensure_ascii=False)[:800]}")
        items = facts.get("items") or facts.get("rows") or []
        print(f"  items/rows = {len(items)} 条")
        for entry in items[:5]:
            print(f"    - {entry.get('key') or entry.get('name')} "
                  f"opp={entry.get('opportunity_id') or entry.get('opportunityId')} "
                  f"items={len(entry.get('panel_items') or entry.get('items') or [])} "
                  f"count={entry.get('panel_count')} issue={entry.get('panel_issue') or entry.get('error')}")
    with db() as connection:
        rows = connection.execute(
            "SELECT target_key, status, match_count, opportunity_id FROM submissions"
            " WHERE module='opportunity' AND match_count>0 ORDER BY labels DESC LIMIT 8").fetchall()
        print(f"\n台账里有商品的商机 {len(rows)} 个：")
        for entry in rows:
            print(f"  {entry['target_key']} · {entry['match_count']} 件 · opp={entry['opportunity_id']} · {entry['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
