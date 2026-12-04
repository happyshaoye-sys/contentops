"""登录闸门：单管理员账号 + 服务端会话 + 登录失败限流。

交付给第三方（私有化部署）时，中台默认**必须登录才能用**：
  - 页面：未登录访问任何页面都 302 到 /login；
  - 接口：未登录一律 401（只有 /api/login、/api/health 和扩展通道例外）；
  - 密钥类设置（素材大师 token、模型 key）**不回传明文**，只能通过 `tools/set_secret.py` 写。

账号存在 `users` 表；密码用 scrypt 加盐哈希（werkzeug 那套 pbkdf2 也行，但 scrypt 更抗 GPU）。
第一次启动没有账号时自动建一个 admin，初始密码写到 `data/首次登录.txt` 并打日志——
交付包里请让对方登录后立刻改密码（页面右上角「改密码」）。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from flask import request, session

from . import db

USERNAME = "admin"
SESSION_KEY = "contentops_user"
LOCK_AFTER = 5              # 连续失败几次开始锁
LOCK_SECONDS = 120          # 锁多久
# 初始密码的字符表：去掉 l/I/1、O/0 这类容易看错抄错的字符
PASSWORD_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# 这些设置项属于凭证：接口永远不回明文，前端只显示"已配置/未配置"
SECRET_SETTINGS = (
    "buyershow_token", "gemini_api_key", "ark_api_key", "seedance_api_key",
    "publisher_secret", "taobao_app_key", "taobao_app_secret", "taobao_session",
    "opportunity_api_cookie",
)
MASK = "••••••••"

_FAILS = {}                 # {(ip, username): [失败次数, 锁定截止时间]}


# ------------------------------------------------------------------ 账号表
def ensure_tables(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            created_at TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT '',
            last_login TEXT NOT NULL DEFAULT '',
            disabled INTEGER NOT NULL DEFAULT 0
        );
    """)


def hash_password(password: str, salt: str = "") -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(str(password).encode("utf-8"), salt=bytes.fromhex(salt),
                            n=2 ** 14, r=8, p=1, dklen=32)
    return salt, digest.hex()


def verify_password(password: str, salt: str, expected: str) -> bool:
    try:
        _, digest = hash_password(password, salt)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, str(expected))


def count_users(connection) -> int:
    ensure_tables(connection)
    return int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] or 0)


def get_user(connection, username: str):
    ensure_tables(connection)
    row = connection.execute("SELECT * FROM users WHERE username=?", (str(username),)).fetchone()
    return dict(row) if row else None


def set_password(connection, username: str, password: str) -> None:
    """建号或改密（改密后 last_login 不动）。"""
    ensure_tables(connection)
    if len(str(password)) < 8:
        raise ValueError("密码至少 8 位")
    salt, digest = hash_password(password)
    now = db.now()
    existing = get_user(connection, username)
    if existing:
        connection.execute(
            "UPDATE users SET salt=?, password_hash=?, updated_at=? WHERE username=?",
            (salt, digest, now, username))
    else:
        connection.execute(
            "INSERT INTO users (username, salt, password_hash, role, created_at, updated_at)"
            " VALUES (?, ?, ?, 'admin', ?, ?)", (username, salt, digest, now, now))


def ensure_admin(connection):
    """没有账号就建一个 admin。返回 (username, 初始明文密码或空, 是否新建)。"""
    ensure_tables(connection)
    if count_users(connection) > 0:
        return USERNAME, "", False
    password = str(os.environ.get("CONTENTOPS_ADMIN_PASSWORD") or "").strip()
    generated = False
    if len(password) < 8:
        password = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(12))
        generated = True
    set_password(connection, USERNAME, password)
    if generated:
        try:
            (db.DATA / "首次登录.txt").write_text(
                f"用户名：{USERNAME}\n密码：{password}\n"
                "（密码区分大小写；复制时别把行尾空格或换行带进去）\n"
                "登录后请立刻在页面左下角「改密码」把它换掉，然后删除本文件。\n"
                "忘了密码：在服务器上运行 python tools/reset_admin.py 你要的新密码\n",
                encoding="utf-8")
        except OSError:
            pass
    return USERNAME, password, True


# ------------------------------------------------------------------ 会话
def current_user():
    """当前登录用户名；未登录返回空串。"""
    return str(session.get(SESSION_KEY) or "")


def login_session(username: str, remember: bool = False) -> None:
    session.clear()
    session[SESSION_KEY] = str(username)
    session.permanent = bool(remember)


def logout_session() -> None:
    session.clear()


def _client_ip() -> str:
    return request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()


def locked_for(username: str) -> int:
    """还剩多少秒锁着；0 表示没锁。"""
    state = _FAILS.get((_client_ip(), str(username)))
    if not state:
        return 0
    remain = int(state[1] - time.time())
    return max(0, remain)


def authenticate(connection, username: str, password: str):
    """成功返回 user dict，失败返回 None；带失败计数与短时锁定。"""
    username = str(username or "").strip()
    remain = locked_for(username)
    if remain:
        raise ValueError(f"连续登录失败次数过多，请 {remain} 秒后再试")
    user = get_user(connection, username)
    ok = bool(user) and not int(user.get("disabled") or 0) \
        and verify_password(password, user["salt"], user["password_hash"])
    key = (_client_ip(), username)
    if not ok:
        fails = (_FAILS.get(key) or [0, 0])[0] + 1
        _FAILS[key] = [fails, time.time() + LOCK_SECONDS if fails >= LOCK_AFTER else 0]
        return None
    _FAILS.pop(key, None)
    connection.execute("UPDATE users SET last_login=? WHERE username=?", (db.now(), username))
    return user


def change_password(connection, username: str, old: str, new: str) -> None:
    user = get_user(connection, username)
    if not user or not verify_password(old, user["salt"], user["password_hash"]):
        raise ValueError("原密码不对")
    if str(old) == str(new):
        raise ValueError("新密码不能和原密码一样")
    set_password(connection, username, new)


# ------------------------------------------------------------------ 密钥脱敏
def is_secret(key: str) -> bool:
    return str(key) in SECRET_SETTINGS


def mask_settings(values: dict) -> dict:
    """把凭证类设置换成掩码，只保留"配置了没有"。"""
    out = dict(values or {})
    for key in SECRET_SETTINGS:
        if key in out and str(out[key] or ""):
            out[key] = MASK
            out[f"{key}__set"] = True
    return out


def is_mask(value) -> bool:
    return str(value or "") == MASK
