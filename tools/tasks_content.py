"""内容中心联调小工具：列出最近的内容任务，方便挑一个跑自检。

用法：
  python tools/tasks_content.py          # 列出最近 5 条内容任务
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT id, status, product_id, title, caption, tags, asset, channel_pref, position_type"
    " FROM tasks WHERE module='content' ORDER BY created_at DESC LIMIT 5").fetchall()
for row in rows:
    print(f"{row['id']}  {row['status']:<12} 商品 {row['product_id']}  asset={row['asset']!r}")
    print(f"   标题：{row['title']!r}")
    print(f"   正文：{str(row['caption'])[:80]!r}（{len(str(row['caption'] or ''))} 字）")
    print(f"   话题：{row['tags']!r}")
