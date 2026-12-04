"""把某批已出图的图补归档到共享盘（验证目录规范 / 补跑历史批次）。

用法：
  python tools/archive_run.py bs-1796100524-e2da1894
  python tools/archive_run.py --check        # 只看目标目录算得对不对，不写盘
"""

import io
import sys
from datetime import datetime

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import archive, db  # noqa: E402


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    with db.connect() as connection:
        if arg in ("", "--check"):
            root = archive.archive_root(connection)
            print("归档根目录:", root or "（已关闭）")
            for product in ("1000006456772", "979734579639"):
                code = archive.style_code_for(connection, "basichouse_jituan", product)
                print(f"  {product} 款号={code or '（缺）'}")
                print(f"    → {archive.target_dir(root, code, product, datetime.now())}")
            return
        summary = archive.archive_run(connection, arg)
    print(f"批次 {arg}：处理 {summary['runs']} 个商品，复制 {summary['copied']} 张")
    for error in summary["errors"]:
        print("  失败:", error)


if __name__ == "__main__":
    main()
