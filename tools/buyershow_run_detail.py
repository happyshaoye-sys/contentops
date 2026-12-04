"""看一批买家秀到底卡在哪：run/item/post 三张表的原始字段。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796032940-db6e728f"


def main():
    with db.connect() as connection:
        run = dict(connection.execute(
            "SELECT * FROM buyershow_runs WHERE run_id=?", (RUN,)).fetchone())
        print("run:", run["status"], "provider=", run["provider"], "style=", run["style"],
              "count=", run["count"], "points=", run["points"], "updated=", run["updated_at"])
        for item in connection.execute(
                "SELECT * FROM buyershow_items WHERE run_id=?", (RUN,)):
            item = dict(item)
            scenes = json.loads(item.get("scenes") or "[]")
            copies = json.loads(item.get("copies") or "[]")
            print(f"  item {item['product_id']}: key={(item.get('input_oss_key') or '')[:26]!r}"
                  f" err={item.get('error')!r} scenes={len(scenes)} copies={len(copies)}")
        for post in connection.execute(
                "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx", (RUN,)):
            post = dict(post)
            print(f"  post {post['product_id']}#{post['idx']}: {post['status']}"
                  f" task={post.get('task_id')!r} err={(post.get('error') or '')[:70]!r}"
                  f" sub={post.get('submitted_at')!r} next={post.get('next_at')!r}")
        print("settings:", {k: v for k, v in connection.execute(
            "SELECT key, value FROM settings WHERE key LIKE 'buyershow%'")})


if __name__ == "__main__":
    main()
