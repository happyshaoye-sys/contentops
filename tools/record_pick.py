"""录制选片接口：起一次「只选中+确认上传」的任务，并实时打印回执，
人工在浏览器里点一下弹层里的视频卡片，脚本会把那一刻触发的后台接口打出来。

用法：
  python tools/record_pick.py                 # 默认商品与成片
  python tools/record_pick.py --product 1068905091417 --video "<绝对路径>" --minutes 6
"""

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
DEFAULT_PRODUCT = "1068905091417"
DEFAULT_VIDEO = r"E:\06-运营\小插件\内容管理看板\data\output\_attach\1068905091417-f8b648fd.mp4"


def post(path, payload):
    request = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def snapshot(rpa_id):
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    connection.close()
    if row is None:
        return None, {}
    try:
        return row["status"], json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        return row["status"], {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", default=DEFAULT_PRODUCT)
    parser.add_argument("--video", default=DEFAULT_VIDEO)
    parser.add_argument("--shop", default="basichouse_jituan")
    parser.add_argument("--minutes", type=float, default=6)
    args = parser.parse_args()

    started = post("/api/content/attach-video", {
        "shop": args.shop, "product_id": args.product, "video_path": args.video, "skip_upload": True,
    })
    if not started.get("ok"):
        print("排队失败：", json.dumps(started, ensure_ascii=False))
        return 1
    rpa_id = started["rpa_id"]
    print(f"已排队 {rpa_id[:8]}")
    print(">>> 现在请在浏览器「视频选择」弹层里点一下目标视频的缩略图（窗口内有效）")
    print("    点完扩展会自动点「确认上传」并回查商品视频位。\n")

    deadline = time.time() + args.minutes * 60
    last_note = ""
    while time.time() < deadline:
        time.sleep(15)
        status, result = snapshot(rpa_id)
        facts = result.get("facts") or {}
        state = facts.get("state") or {}
        count = state.get("count")
        line = f"[{time.strftime('%H:%M:%S')}] {status} 确认上传({count})"
        if line != last_note:
            print(line)
            last_note = line
        if count:
            print("  ✓ 已选中，扩展应已点确认上传")
        if status in ("done", "failed"):
            print("\n回执：", str(result.get("message"))[:200])
            print("录到的接口：")
            recorded = facts.get("recorded") or []
            if not recorded:
                print("  （空：这段时间没有点选动作，或接口没走 fetch/XHR）")
            for frame in recorded:
                for call in frame.get("calls") or []:
                    print(f"  - {call.get('kind')} {call.get('method')} {str(call.get('url'))[:140]}")
                    if call.get("body"):
                        print(f"    body: {str(call.get('body'))[:300]}")
            return 0
    print("时间到，任务未结束（可能仍在等人工点选）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
