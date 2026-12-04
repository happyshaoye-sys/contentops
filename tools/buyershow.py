"""买家秀 · 命令行入口。

用法：
  python tools/buyershow.py token                 从浏览器读 ps_token
  python tools/buyershow.py me                    看 token 与额度
  python tools/buyershow.py contract              探测后端接口契约
  python tools/buyershow.py start 1068905091417 <主图路径或URL> [--count 1] [--style product]
  python tools/buyershow.py state [run_id]        看批次进度（不填 run_id 就列最近批次）
  python tools/buyershow.py watch <run_id>        盯一个批次直到 done
"""

import io
import json
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"
DB = "data/jobs.sqlite3"


def get(path, params=None):
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def settings():
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    rows = connection.execute("SELECT key, value FROM settings WHERE key LIKE 'buyershow%'").fetchall()
    connection.close()
    out = {}
    for row in rows:
        try:
            out[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            out[row["key"]] = row["value"]
    return out


def read_job(rpa_id):
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        return None, {}
    try:
        return row["status"], json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        return row["status"], {}


def cmd_token(wait=90):
    started = post("/api/buyershow/token", {})
    if not started.get("ok"):
        print("enqueue failed:", json.dumps(started, ensure_ascii=False))
        return 1
    rpa_id = started["rpa_id"]
    print("queued:", rpa_id, started.get("message"))
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(3)
        status, result = read_job(rpa_id)
        if status in ("done", "failed"):
            print("status:", status, "|", str(result.get("message") or "")[:200])
            facts = result.get("facts") or {}
            if facts.get("me"):
                print("额度:", json.dumps(facts["me"], ensure_ascii=False))
            return 0 if status == "done" else 1
        print("...", status)
    print("timeout")
    return 1


def cmd_me():
    print(json.dumps({k: ("***" + str(v)[-6:] if k == "buyershow_token" else v)
                      for k, v in settings().items()}, ensure_ascii=False, indent=2))
    return 0


def _fetch(url, token, method="GET", body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")[:800]
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")[:400]
    except Exception as error:  # noqa: BLE001
        return 0, f"{type(error).__name__}: {error}"


def cmd_contract():
    values = settings()
    token = values.get("buyershow_token")
    origin = (values.get("buyershow_origin") or "https://app.petermiao1996.top").rstrip("/")
    if not token:
        print("还没有 token，先跑：python tools/buyershow.py token")
        return 1
    for method, path, body in [("GET", "/api/me", None)]:
        code, text = _fetch(origin + path, token, method, body)
        print(f"\n=== {method} {path} -> {code}")
        print(text[:700])
    return 0


def cmd_start(product_id, image, count, style):
    started = post("/api/buyershow/start", {
        "products": [{"product_id": product_id, "image": image}],
        "count": count, "style": style, "publish_mode": "review"})
    if not started.get("ok"):
        print("start failed:", json.dumps(started, ensure_ascii=False))
        return 1
    print("run:", started["run_id"], "| 报价:", started.get("quote_points"), "点")
    print("上传:", json.dumps(started.get("uploaded"), ensure_ascii=False))
    return 0


def cmd_state(run_id=""):
    data = get("/api/buyershow/state", {"run_id": run_id} if run_id else None)
    if not data.get("ok"):
        print(json.dumps(data, ensure_ascii=False))
        return 1
    if not run_id:
        for row in data.get("runs") or []:
            print(f"{row['run_id']} {row['status']:10} {row['count']} 篇 {row.get('points')} 点 "
                  f"{row.get('created_at')}")
        return 0
    summary = data.get("summary") or {}
    print("line:", summary.get("line"))
    for item in data.get("items") or []:
        scenes = item.get("scenes") or []
        print(f"\n商品 {item['product_id']} | oss={str(item.get('input_oss_key'))[:18]}… "
              f"| 场景 {len(scenes)} 条 | 文案 {len(item.get('copies') or [])} 条")
        for idx, scene in enumerate(scenes[:4], 1):
            print(f"  场景{idx}: {str((scene or {}).get('zh'))[:60]}")
        if item.get("error"):
            print("  error:", str(item["error"])[:160])
    for row in data.get("posts") or []:
        print(f"  第{row['idx']}篇 {row['status']:10} {row['publish']:8} "
              f"{row.get('points')}点 {len(row.get('image_urls') or [])}张 "
              f"{str(row.get('title'))[:20]} {str(row.get('error'))[:60]}")
        for url in row.get("image_urls") or []:
            print("     ", url)
    return 0


def cmd_watch(run_id, timeout=900):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = get("/api/buyershow/state", {"run_id": run_id})
        run = (data or {}).get("run") or {}
        summary = (data or {}).get("summary") or {}
        print(f"[{time.strftime('%H:%M:%S')}] {run.get('status')} | {summary.get('line')}")
        if run.get("status") in ("done", "discarded", "reviewed"):
            for row in data.get("posts") or []:
                print(f"  第{row['idx']}篇 {row['status']} {row.get('points')}点 "
                      f"{len(row.get('image_urls') or [])}张")
                for url in row.get("image_urls") or []:
                    print("   ", url)
            return 0
        time.sleep(5)
    print("timeout")
    return 1


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else "me"
    rest = sys.argv[2:]
    if command == "token":
        return cmd_token()
    if command == "contract":
        return cmd_contract()
    if command == "start":
        if len(rest) < 2:
            print("用法：python tools/buyershow.py start <商品ID> <主图路径或URL> [--count N] [--style product|model]")
            return 2
        count = 1
        style = "product"
        args = rest[2:]
        for index, arg in enumerate(args):
            if arg == "--count" and index + 1 < len(args):
                count = int(args[index + 1])
            elif arg == "--style" and index + 1 < len(args):
                style = args[index + 1]
        return cmd_start(rest[0], rest[1], count, style)
    if command == "state":
        return cmd_state(rest[0] if rest else "")
    if command == "watch":
        if not rest:
            print("用法：python tools/buyershow.py watch <run_id>")
            return 2
        return cmd_watch(rest[0])
    return cmd_me()


if __name__ == "__main__":
    sys.exit(main())
