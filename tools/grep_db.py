"""在库里搜一个字符串（视频ID / 素材名之类），看它在哪张表、哪条记录里出现过。

用法：python tools/grep_db.py 1822742126151908
"""

import io
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

needle = sys.argv[1]
connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
tables = [row[0] for row in connection.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print("表：", tables)

for table in tables:
    try:
        columns = [row["name"] for row in connection.execute(f"PRAGMA table_info({table})")]
    except sqlite3.Error:
        continue
    text_columns = [name for name in columns
                    if name not in ("id", "rowid")]
    if not text_columns:
        continue
    where = " OR ".join(f"CAST({name} AS TEXT) LIKE ?" for name in text_columns)
    try:
        rows = connection.execute(
            f"SELECT * FROM {table} WHERE {where} LIMIT 5",
            tuple(f"%{needle}%" for _ in text_columns)).fetchall()
    except sqlite3.Error as error:
        print(f"  {table}: 查询失败 {error}")
        continue
    if rows:
        print(f"\n=== {table}：{len(rows)} 条命中 ===")
        for row in rows:
            for key in row.keys():
                value = str(row[key])
                if needle in value:
                    print(f"  [{key}] …{value[max(0, value.find(needle) - 120):value.find(needle) + 160]}…")
connection.close()
