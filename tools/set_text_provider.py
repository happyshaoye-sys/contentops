"""切换买家秀文本通道（beicai=素材大师 / local=中台自建）。

用法：
  python tools/set_text_provider.py            # 看当前值
  python tools/set_text_provider.py local      # 切到自建
  python tools/set_text_provider.py beicai     # 切回素材大师
"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, db  # noqa: E402


def main():
    want = sys.argv[1].strip().lower() if len(sys.argv) > 1 else ""
    with db.connect() as connection:
        if want in ("local", "beicai"):
            db.set_setting(connection, "buyershow_text_provider", want)
            print(f"文本通道已切换为 {want}")
        current = buyershow.text_provider_of(connection)
    print(f"当前文本通道：{current}"
          f"（{'中台自建场景+文案' if current == 'local' else '素材大师 scene-plan/copy'}）")


if __name__ == "__main__":
    main()
