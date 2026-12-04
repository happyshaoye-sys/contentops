"""视频已生成但回写失败时的补救：归档 mp4 + 把 video_key/video_status 补上（不重新生成）。

用法：python tools/video_backfill.py <run_id> <product_id> <idx> <mp4 相对路径>
"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import archive, buyershow, db  # noqa: E402


def main():
    if len(sys.argv) < 5:
        print("用法：python tools/video_backfill.py <run_id> <product_id> <idx> <mp4 相对路径>")
        return 1
    run_id, product_id, idx = sys.argv[1], sys.argv[2], int(sys.argv[3])
    relative = sys.argv[4]
    path = (Path(db.DATA).resolve().parent / relative).resolve()
    if not path.is_file():
        print("文件不存在：", path)
        return 1
    with db.connect() as connection:
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        shop_id = str(dict(run)["shop_id"]) if run is not None else ""
        info = archive.archive_images(connection, shop_id=shop_id, product_id=product_id,
                                      paths=[path], run_id=run_id)
        connection.execute(
            "UPDATE buyershow_posts SET video_key=?, video_status='ready', video_archive_dir=?,"
            " error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
            (f"local:{relative}", str(info.get("dir") or ""), db.now(), run_id, product_id, idx))
        db.log(connection, shop_id, "rpa", "买家秀 · 生视频", "补救回写",
               detail=f"{product_id} 第 {idx} 篇｜{path.name}｜归档 {info.get('dir') or '-'}")
    print("已回写 video_key =", f"local:{relative}")
    print("归档目录 =", info.get("dir"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
