"""看执行端心跳相关设置（排查扩展为什么不在线）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    with db.connect() as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(settings)")]
        print("settings 列:", columns)
        for row in connection.execute("SELECT key, value FROM settings ORDER BY key"):
            key = str(row["key"])
            if any(word in key for word in ("rpa", "heartbeat", "client", "extension")):
                print(f"  {key} = {str(row['value'])[:100]}")
        print("\nrpa_heartbeat 表？")
        tables = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%heart%'")]
        print("  ", tables or "（没有 heartbeat 表）")
        for table in tables:
            for row in connection.execute(f"SELECT * FROM {table}"):
                print("  ", dict(row))


if __name__ == "__main__":
    main()
