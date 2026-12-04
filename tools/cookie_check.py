import pathlib
import shutil
import sqlite3
import tempfile
import time

BASE = pathlib.Path(r"C:\Users\Administrator\AppData\Local\Google\Chrome\User Data")

for profile in ("Profile 5", "Default"):
    for sub in ("Network/Cookies", "Cookies"):
        src = BASE / profile / sub
        if not src.exists():
            continue
        dst = src
        conn = sqlite3.connect(f"file:{dst.as_posix()}?immutable=1", uri=True)
        rows = conn.execute(
            "SELECT host_key, name, expires_utc, length(encrypted_value) FROM cookies"
            " WHERE host_key LIKE '%taobao%' ORDER BY host_key LIMIT 40").fetchall()
        print(f"== {profile} ({sub})  cookies={len(rows)}")
        for host, name, expires, size in rows:
            persistent = "持久" if expires > 0 else "会话"
            print(f"   {host:32} {name:28} {persistent} {size}B")
        break
