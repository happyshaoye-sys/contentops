"""把买家秀「已出图」篇的本地图统一转成 JPEG（老批次 png → jpg），并回写 image_keys。

背景：即梦 2K 图下回来是 png，`jimeng_image.download()` 会按 contentType 纠正扩展名，
所以同一批里会出现 `<商品>-p1-1.png` 和 `<商品>-p1-4.jpg` 混着。
新批次在 `buyershow._as_jpeg()` 里已经落库前就转好了，这个脚本负责**存量**。

用法：
  python tools/buyershow_to_jpg.py                 # 只处理还没发布的篇（默认安全档）
  python tools/buyershow_to_jpg.py --run bs-xxx    # 只处理某一批
  python tools/buyershow_to_jpg.py --all           # 所有篇（含已发光合/搜推的，只动本地留档）
  python tools/buyershow_to_jpg.py --dry-run       # 只看会转哪些，不落盘

注意：共享盘归档目录里那批文件名不动（归档发生在出图当时），这里只改本地即梦产物。
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import workflow as flow  # noqa: E402
from contentops import buyershow, db, jimeng_image  # noqa: E402

ARGS = sys.argv[1:]
DRY = "--dry-run" in ARGS
RUN = ""
for index, value in enumerate(ARGS):
    if value == "--run" and index + 1 < len(ARGS):
        RUN = ARGS[index + 1]
INCLUDE_PUBLISHED = "--all" in ARGS


def main():
    converted_posts = 0
    converted_files = 0
    skipped = 0
    with db.connect() as connection:
        sql = "SELECT run_id, product_id, idx, status, publish, image_keys FROM buyershow_posts" \
              " WHERE COALESCE(image_keys,'[]') LIKE '%local:%'"
        args = []
        if RUN:
            sql += " AND run_id=?"
            args.append(RUN)
        if not INCLUDE_PUBLISHED:
            sql += " AND status='generated' AND publish IN ('pending','space_ready','upload_failed')"
        for row in connection.execute(sql, args):
            try:
                keys = json.loads(row["image_keys"] or "[]")
            except (TypeError, ValueError):
                continue
            changed = False
            new_keys = []
            for key in keys:
                if not str(key).startswith("local:"):
                    new_keys.append(key)
                    continue
                path = jimeng_image.ROOT / str(key).split(":", 1)[1]
                if path.suffix.lower() in (".jpg", ".jpeg") or not path.is_file():
                    new_keys.append(key)
                    continue
                print(f"  转码 {path.name}  ← {row['run_id']} {row['product_id']} 第{row['idx']}篇")
                if DRY:
                    skipped += 1
                    new_keys.append(key)
                    continue
                final = buyershow._as_jpeg(path)
                if final.suffix.lower() in (".jpg", ".jpeg"):
                    converted_files += 1
                    changed = True
                    new_keys.append("local:" + final.relative_to(jimeng_image.ROOT).as_posix())
                else:
                    skipped += 1
                    new_keys.append(key)
            if changed:
                converted_posts += 1
                connection.execute(
                    "UPDATE buyershow_posts SET image_keys=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=?",
                    (json.dumps(new_keys, ensure_ascii=False), db.now(),
                     row["run_id"], row["product_id"], row["idx"]))
                db.log(connection, flow.DEFAULT_SHOP if hasattr(flow, "DEFAULT_SHOP") else "local",
                       "local", "买家秀 · 图片转 JPEG",
                       f"第{row['idx']}篇 {row['product_id']}",
                       detail=f"{row['run_id']}：{len(new_keys)} 张")
    print(f"{'[dry-run] ' if DRY else ''}完成：转码 {converted_files} 张 / {converted_posts} 篇，"
          f"跳过 {skipped} 张")


if __name__ == "__main__":
    main()
