"""把「无批次」的视频关联到某个买家秀批次/商品，之后就能进视频仓库一键发布。

用法：
  python tools/video_attach.py <video_id> <run_id> <product_id> <idx>
  python tools/video_attach.py --list        # 列出仓库里的视频与关联情况
"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, videos  # noqa: E402


def main():
    args = sys.argv[1:]
    with db.connect() as connection:
        if not args or args[0] == "--list":
            for item in videos.list_videos(connection, 50):
                linked = "已关联" if item["run_id"] and item["product_id"] else "无批次"
                print(f"  {item['video_id']}｜{item['product_id'] or '—'}｜第 {item['idx']} 篇"
                      f"｜{linked}｜{str(item['path']).split('/')[-1]}")
            return 0
        if len(args) < 4:
            print("用法：python tools/video_attach.py <video_id> <run_id> <product_id> <idx>")
            return 1
        video_id, run_id, product_id, idx = args[0], args[1], args[2], int(args[3])
        row = connection.execute("SELECT * FROM video_assets WHERE video_id=?",
                                 (video_id,)).fetchone()
        if row is None:
            print("没有这条视频")
            return 1
        post = connection.execute(
            "SELECT image_keys, title, body, topics FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", (run_id, product_id, idx)).fetchone()
        if post is None:
            print("这个批次里没有对应的篇，先确认 run_id / product_id / idx")
            return 1
        connection.execute(
            "UPDATE video_assets SET run_id=?, product_id=?, idx=?, note=? WHERE video_id=?",
            (run_id, product_id, idx, "手动关联批次", video_id))
        try:
            import json
            keys = json.loads(post["image_keys"] or "[]")
        except ValueError:
            keys = []
        if keys and not (row["poster"] or ""):
            connection.execute("UPDATE video_assets SET poster=? WHERE video_id=?",
                               (str(keys[0]), video_id))
        print(f"已关联：{video_id} → {run_id} / {product_id} 第 {idx} 篇（现在可以在仓库里发布）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
