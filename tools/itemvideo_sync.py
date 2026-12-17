"""协议挂商品视频位（主图视频位）：读现有列表 → 追加 → itemvideo.save。

用法：
    python tools/itemvideo_sync.py <商品ID> --dry-run                # 只读，看清现有视频列表
    python tools/itemvideo_sync.py <商品ID> --video-id <videoId>     # 真写（需先 dry-run 确认）
    python tools/itemvideo_sync.py <商品ID> --video-id <videoId> --type 穿搭展示
"""
import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SHOP = "basichouse_jituan"


def main():
    args = sys.argv[1:]
    if not args or not args[0].isdigit():
        print(__doc__)
        return 1
    item_id = args[0]
    video_id = ""
    video_type = "宝贝讲解"
    dry_run = "--dry-run" in args
    for index, token in enumerate(args):
        if token == "--video-id" and index + 1 < len(args):
            video_id = args[index + 1]
        if token == "--type" and index + 1 < len(args):
            video_type = args[index + 1]

    payload = {"module": "content", "shop_id": SHOP, "item_id": item_id,
               "video_id": video_id, "video_type": video_type, "dry_run": dry_run}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'itemvideo_sync', ?, 'queued', NULL, '', '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    mode = "只读" if dry_run else "写入"
    print(f"已排队（{mode}）：{rpa_id}｜商品={item_id}｜videoId={video_id or '-'}｜类型={video_type}")

    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(3)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            print(f"status={row['status']}")
            print(f"message={data.get('message')}")
            for step in facts.get("steps") or []:
                print(f"  {'OK ' if step.get('ok') else '!! '}{step.get('name')}｜{step.get('detail')}")
            if facts.get("existing") is not None:
                print(f"existing_count={facts.get('existing_count')}")
                for entry in facts.get("existing") or []:
                    print(f"   {entry.get('videoId')} / status={entry.get('status')} / "
                          f"type={entry.get('videoType') or '-'}")
                print(f"list_len={facts.get('list_len')}")
            if facts.get("videos_sent"):
                print(f"videos_sent={facts.get('videos_sent')}")
            if facts.get("response"):
                print(f"response={facts.get('response')}")
            if facts.get("list_head"):
                head = str(facts.get("list_head"))
                print("list_head(前 1200 字符)：")
                print(head[:1200])
            return 0 if row["status"] == "done" else 1
        print("...", row["status"])
    print("超时")
    return 1


if __name__ == "__main__":
    sys.exit(main())
