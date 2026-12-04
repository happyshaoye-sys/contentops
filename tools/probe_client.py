"""探针客户端：POST /api/content/probe-links 排队，然后直接读库里这条 rpa 的回执打印。

用法示例：
  python tools/probe_client.py --url "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic" --rows
  python tools/probe_client.py --url ... --click-js "(...)()" --dump-text "该商品素材"
"""

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
DB = "data/jobs.sqlite3"


def post(path, payload):
    request = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def read_job(rpa_id):
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        return None, {}
    try:
        result = json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        result = {"message": "(回执 JSON 截断)"}
    return row["status"], result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--text", default="", help="按可见文字点一下（li/button/a 等）")
    parser.add_argument("--x", type=int, default=None)
    parser.add_argument("--y", type=int, default=None)
    parser.add_argument("--rows", action="store_true")
    parser.add_argument("--dump-text", dest="dump_text", default="")
    parser.add_argument("--click-js", dest="click_js", default="",
                        help="按表格列点击：写表头文字（如 视频），或传 JSON 规格")
    parser.add_argument("--row-index", dest="row_index", type=int, default=0)
    parser.add_argument("--next-text", dest="next_text", default="",
                        help="点开小菜单后再按文字点第二下（如 视频上传）")
    parser.add_argument("--inner", default="i,svg,img", help="格子里再选一层，默认取图标")
    parser.add_argument("--shop", default="local")
    parser.add_argument("--wait", type=int, default=120)
    args = parser.parse_args()

    payload = {"shop": args.shop, "url": args.url, "click_text": args.text}
    if args.x is not None and args.y is not None:
        payload["click_point"] = {"x": args.x, "y": args.y}
    if args.rows:
        payload["dump_rows"] = True
    if args.dump_text:
        payload["dump_text"] = args.dump_text
    if args.click_js:
        if args.click_js.strip().startswith("{"):
            payload["click_find"] = json.loads(args.click_js)
        else:
            payload["click_find"] = {"header": args.click_js, "row_index": args.row_index,
                                     "inner": args.inner}
        if args.next_text:
            payload["click_find"]["next_text"] = args.next_text

    started = post("/api/content/probe-links", payload)
    if not started.get("ok"):
        print("enqueue failed:", json.dumps(started, ensure_ascii=False))
        return 1
    probe_id = started["probe_id"]
    print("queued:", probe_id, started.get("message"))

    deadline = time.time() + args.wait
    while time.time() < deadline:
        time.sleep(3)
        status, result = read_job(probe_id)
        if status in ("done", "failed"):
            print("status:", status)
            print("message:", str(result.get("message") or "")[:600])
            facts = result.get("facts") or {}
            print("facts keys:", list(facts.keys()))
            if facts.get("click_js_result"):
                print("click_js:", json.dumps(facts["click_js_result"], ensure_ascii=False))
            if facts.get("click"):
                print("click_text:", json.dumps(facts["click"], ensure_ascii=False))
            if facts.get("shot"):
                print("shot:", facts["shot"])
            print("nodeHtml:", len(facts.get("nodeHtml") or ""))
            return 0
    print("timeout")
    return 1


if __name__ == "__main__":
    sys.exit(main())
