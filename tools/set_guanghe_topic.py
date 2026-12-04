"""设置光合发布默认挂的话题活动（发图文 / 发视频都带）。

用法：
  python tools/set_guanghe_topic.py                  # 看当前值
  python tools/set_guanghe_topic.py 秋冬时髦新穿搭    # 设成这个
  python tools/set_guanghe_topic.py --off            # 置空 = 不选话题
"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402


def main():
    arg = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    with db.connect() as connection:
        if arg:
            db.set_setting(connection, "guanghe_topic", "" if arg == "--off" else arg)
            print(f"已写入 guanghe_topic = {'' if arg == '--off' else arg!r}")
        value = engine.guanghe_topic(connection)
    print(f"当前光合默认话题：{value or '（空：不选话题）'}")


if __name__ == "__main__":
    main()
