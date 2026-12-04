"""把商机提报规则写进设置：每商机 10 件、单批 50 件。"""

import json
import sqlite3
from datetime import datetime, timezone

conn = sqlite3.connect(r"data/jobs.sqlite3")
now = datetime.now(timezone.utc).isoformat(timespec="seconds")
for key, value in (("opportunity_per_trend", 10), ("opportunity_batch_max", 50)):
    conn.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), now))
conn.commit()
for row in conn.execute("SELECT key, value FROM settings WHERE key LIKE 'opportunity_%'"):
    print(f"  {row[0]} = {row[1]}")
