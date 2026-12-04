"""写凭证类设置（密钥）——不在网页里暴露，只能命令行写。

用法：
  python tools/set_secret.py buyershow_token=xxxxx
  python tools/set_secret.py gemini_api_key=AQ.xxx gemini_text_model=gemini-flash-lite-latest
  python tools/set_secret.py --list          # 只显示哪些已配置，不打印明文

支持一次写多个 key=value。写进 data/jobs.sqlite3 的 settings 表；网页只显示"已配置/未配置"。
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import auth, db  # noqa: E402


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return
    with db.connect() as connection:
        if args[0] == "--list":
            values = db.all_settings(connection)
            for key in auth.SECRET_SETTINGS:
                mark = "已配置" if str(values.get(key) or "") else "未配置"
                print(f"  {key:<24} {mark}")
            return
        updates = {}
        for item in args:
            if "=" not in item:
                raise SystemExit(f"格式应为 key=value：{item}")
            key, _, value = item.partition("=")
            key, value = key.strip(), value.strip()
            if not key or not value:
                raise SystemExit(f"空值不接受：{item}")
            if key not in auth.SECRET_SETTINGS and key not in ("gemini_text_model", "buyershow_origin"):
                print(f"  提示：{key} 不属于凭证类设置，仍会写入，但网页里能看到明文")
            updates[key] = value
        for key, value in updates.items():
            db.set_setting(connection, key, value)
        db.log(connection, "local", "local", "写入凭证", "成功",
               detail=",".join(sorted(updates)))
    for key in updates:
        print(f"  {key} 已写入（长度 {len(updates[key])}，不回显）")
    print("网页「系统设置」里只会显示已配置，不会显示内容。")


if __name__ == "__main__":
    main()
