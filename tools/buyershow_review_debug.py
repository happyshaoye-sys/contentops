"""在进程内直接跑 review，拿真实 traceback。"""

import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from contentops import buyershow, db

run_id = sys.argv[1] if len(sys.argv) > 1 else ""
selected = sys.argv[2:] or None

with db.connect() as connection:
    try:
        result = buyershow.review(connection, run_id, "publish", selected=selected)
        print("OK:", result)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
