"""查看或单独切换生图中心的场景和文案来源。

用法：
  python tools/set_text_provider.py                 # 查看两个通道
  python tools/set_text_provider.py local           # 场景用中台本地规划
  python tools/set_text_provider.py --copy beicai   # 文案用素材大师
"""

import argparse
import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, db  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("scene", nargs="?", choices=("local", "beicai"))
    parser.add_argument("--copy", choices=("local", "beicai"))
    args = parser.parse_args()
    with db.connect() as connection:
        if args.scene:
            db.set_setting(connection, "buyershow_text_provider", args.scene)
        if args.copy:
            db.set_setting(connection, "buyershow_copy_provider", args.copy)
        print(f"场景：{buyershow.text_provider_of(connection)}")
        print(f"文案：{buyershow.copy_provider_of(connection)}")


if __name__ == "__main__":
    main()
