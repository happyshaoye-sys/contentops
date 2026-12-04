"""重设管理员密码（忘记密码时在服务器上跑）。

用法：
  python tools/reset_admin.py                # 生成一个随机密码并打印
  python tools/reset_admin.py 我的新密码      # 指定新密码（至少 8 位）
  python tools/reset_admin.py --user ops 新密码

密码用 scrypt 加盐存库，脚本只写不读，不回显任何旧值。
"""

import io
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import auth, db  # noqa: E402


def main():
    args = [item for item in sys.argv[1:]]
    username = auth.USERNAME
    if args[:1] == ["--user"]:
        if len(args) < 2:
            raise SystemExit("用法：python tools/reset_admin.py --user <用户名> [新密码]")
        username = args[1]
        args = args[2:]
    password = args[0] if args else secrets.token_urlsafe(9)
    if len(password) < 8:
        raise SystemExit("密码至少 8 位")
    with db.connect() as connection:
        existing = auth.get_user(connection, username)
        auth.set_password(connection, username, password)
        db.log(connection, "local", "local", "重设密码", "成功", detail=username)
    print(("已重设" if existing else "已新建") + f"账号 {username} 的密码：{password}")
    print("去 http://127.0.0.1:18765/login 登录后请在侧栏「改密码」换成自己的。")


if __name__ == "__main__":
    main()
