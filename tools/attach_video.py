"""触发一次「主图视频直传」并等回执。

用法：python tools/attach_video.py <product_id> <video_path> [--shop basichouse_jituan]
"""

import argparse
import io
import json
import sqlite3
import sys
import time
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

# 本机控制台是 GBK，回执里有 ✓ 这类字符，不转 utf-8 会直接抛 UnicodeEncodeError 把结果吞掉
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"


def post(path, payload):
    request = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=60) as response:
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
    parser.add_argument("product_id")
    parser.add_argument("video_path")
    parser.add_argument("--shop", default="basichouse_jituan")
    parser.add_argument("--name", default="", help="弹层里要勾选的视频名（默认取文件名）")
    parser.add_argument("--upload-first", dest="upload_first", action="store_true",
                        help="两段式：先把成片传进素材库（唯一文件名），再自动挂到商品视频位")
    parser.add_argument("--skip-upload", dest="skip_upload", action="store_true",
                        help="不再上传，只做选中+确认上传（审核通过后用）")
    parser.add_argument("--search-key", dest="search_key", default="",
                        help="弹层搜索框里填什么（默认商品ID；按视频ID找素材时填视频ID）")
    parser.add_argument("--pick-any", dest="pick_any", action="store_true",
                        help="不按文件名匹配卡片，直接挑第一条正经卡片（配合 --search-key 用）")
    parser.add_argument("--inspect", dest="inspect_only", action="store_true",
                        help="只搜不挂：把搜到的卡片名字 dump 出来就结束")
    parser.add_argument("--force", dest="force", action="store_true",
                        help="视频位已有视频也继续挂（商品有多个视频坑位时用）")
    parser.add_argument("--manual-capture", dest="manual_capture", action="store_true",
                        help="开弹层并勾好卡后停下，等人工点「确认上传」，把整包请求抓进回执")
    parser.add_argument("--protocol-direct", dest="protocol_direct", action="store_true",
                        help="上传完直接用 videoId 走协议 save 落位：不选卡片、不等审核通过")
    parser.add_argument("--wait", type=int, default=300)
    args = parser.parse_args()

    started = post("/api/content/attach-video",
                   {"shop": args.shop, "product_id": args.product_id, "video_path": args.video_path,
                    "video_name": args.name, "upload_first": args.upload_first,
                    "skip_upload": args.skip_upload, "search_key": args.search_key,
                    "pick_any": args.pick_any, "force": args.force,
                    "inspect_only": args.inspect_only,
                     "manual_capture": args.manual_capture,
                     "protocol_direct": args.protocol_direct})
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
            print("error_type:", result.get("error_type"))
            facts = result.get("facts") or {}
            print("facts:", json.dumps(facts, ensure_ascii=False)[:800])
            return 0 if status == "done" else 1
        print("...", status)
    print("timeout")
    return 1


if __name__ == "__main__":
    sys.exit(main())
