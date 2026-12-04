"""素材库清理：删掉文件名带某前缀的多余副本。

用法：
  先预检（不删）： python tools/cleanup_materials.py 1068905091417 --keep 1068905091417-f8b648fd --dry-run
  真删：          python tools/cleanup_materials.py 1068905091417 --keep 1068905091417-f8b648fd
"""

import argparse
import io
import json
import sqlite3
import sys
import time
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"


def post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def read_job(rpa_id):
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        return None, {}
    try:
        return row["status"], json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        return row["status"], {"message": "(回执 JSON 截断)"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("prefix")
    parser.add_argument("--keep", action="append", default=[], help="要保留的文件名（可重复）")
    parser.add_argument("--shop", default="basichouse_jituan")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true")
    parser.add_argument("--max-delete", dest="max_delete", type=int, default=10)
    parser.add_argument("--wait", type=int, default=180)
    args = parser.parse_args()

    started = post("/api/content/materials-cleanup", {
        "shop": args.shop, "prefix": args.prefix, "keep": args.keep,
        "dry_run": args.dry_run, "max_delete": args.max_delete})
    if not started.get("ok"):
        print("enqueue failed:", json.dumps(started, ensure_ascii=False))
        return 1
    rpa_id = started["rpa_id"]
    print("queued:", rpa_id, started.get("message"))

    deadline = time.time() + args.wait
    while time.time() < deadline:
        time.sleep(4)
        status, result = read_job(rpa_id)
        if status in ("done", "failed"):
            print("status:", status)
            print("message:", str(result.get("message") or "")[:600])
            facts = result.get("facts") or {}
            print("steps:", json.dumps(facts.get("steps") or [], ensure_ascii=False)[:1200])
            if facts.get("cards"):
                print("cards:", json.dumps(facts["cards"], ensure_ascii=False)[:1500])
            if facts.get("deleted"):
                print("deleted:", json.dumps(facts["deleted"], ensure_ascii=False)[:1200])
            return 0 if status == "done" else 1
        print("...", status)
    print("timeout")
    return 1


if __name__ == "__main__":
    sys.exit(main())
