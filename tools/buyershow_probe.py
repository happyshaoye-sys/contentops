"""用中台持有的 token 直接查后端状态（余额 / 单个任务）。

用法：python tools/buyershow_probe.py [task_id]
"""

import io
import json
import sqlite3
import sys
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def token():
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    rows = connection.execute("SELECT key, value FROM settings WHERE key IN "
                             "('buyershow_token','buyershow_origin')").fetchall()
    connection.close()
    values = {}
    for row in rows:
        try:
            values[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            values[row["key"]] = row["value"]
    return values.get("buyershow_token", ""), (values.get("buyershow_origin")
                                               or "https://app.petermiao1996.top").rstrip("/")


def call(origin, token_value, path):
    req = urllib.request.Request(origin + path, headers={"Authorization": f"Bearer {token_value}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, response.read().decode("utf-8", "replace")[:700]
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")[:300]
    except Exception as error:  # noqa: BLE001
        return 0, f"{type(error).__name__}: {error}"


def main():
    token_value, origin = token()
    if not token_value:
        print("no token in settings; run: python tools/buyershow.py token")
        return 1
    code, body = call(origin, token_value, "/api/me")
    print(f"=== /api/me -> {code}")
    try:
        me = json.loads(body) if body.startswith("{") else {}
    except json.JSONDecodeError:
        me = {}
    for key in ("balance_points", "buyer_show_grid4_points", "unlimited", "display_name"):
        if key in me:
            print(f"  {key}: {me[key]}")
    if not body.startswith("{"):
        print(body[:300])
    for task_id in sys.argv[1:]:
        code, body = call(origin, token_value, f"/api/tasks/{task_id}")
        print(f"\n=== /api/tasks/{task_id} -> {code}")
        print(body[:700])
    return 0


if __name__ == "__main__":
    sys.exit(main())
