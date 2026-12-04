"""把最近一次探针的 nodeHtml（容器 outerHTML）落到 tools/_drawer.html，便于细看结构。"""

import json
import pathlib
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute(
    "SELECT rpa_id, result FROM rpa_queue WHERE action='probe_links' ORDER BY updated_at DESC LIMIT 1").fetchone()
print("rpa_id:", row["rpa_id"])
facts = json.loads(row["result"]).get("facts") or {}
html = facts.get("nodeHtml") or ""
print("nodeHtml:", len(html))
pathlib.Path("tools/_drawer.html").write_text(html, encoding="utf-8")
print("bodySample drawer:", "该商品素材" in (facts.get("bodySample") or ""))
