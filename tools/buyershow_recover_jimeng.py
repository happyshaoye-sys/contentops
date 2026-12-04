"""把即梦「图已落盘、写库失败」的篇认回来（不重复花积分）。

用法：
  python tools/buyershow_recover_jimeng.py                 # 最近 20 个即梦批次都扫一遍
  python tools/buyershow_recover_jimeng.py bs-1796032940-db6e728f
"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, db  # noqa: E402


def main():
    run_id = sys.argv[1] if len(sys.argv) > 1 else None
    with db.connect() as connection:
        adopted = buyershow.recover_jimeng(connection, run_id)
        if not adopted:
            print("没有需要认回的篇（sidecar 都在，或都已经是 generated）")
        for row in adopted:
            print(f"  认回 {row['run_id']} 商品 {row['product_id']} 第 {row['idx']} 篇"
                  f"（原状态 {row['from']} → generated）")


if __name__ == "__main__":
    main()
