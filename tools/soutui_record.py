"""起一次「搜推素材接口录制」，期间手工走一遍发布流程。

用法：python tools/soutui_record.py [秒数，默认 90]
"""

import io
import json
import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 90


def main():
    with db.connect() as connection:
        rpa_id = engine.enqueue_soutui_record(connection, "basichouse_jituan", SECONDS)
    engine.wake()
    print(f"已排队录制：{rpa_id}｜窗口 {SECONDS} 秒")
    print("现在请在浏览器里手工走一遍：搜推素材 → 发布素材 → 上传视频 → 确定")
    deadline = time.time() + SECONDS + 120
    while time.time() < deadline:
        time.sleep(8)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            calls = facts.get("interesting") or []
            print(f"\n状态：{row['status']}｜{str(data.get('message'))[:120]}")
            print(f"相关调用 {len(calls)} 条：")
            for call in calls[:25]:
                print(f"  - {call.get('method')} {call.get('api') or call.get('url','')[:90]}")
                body = str(call.get("body") or "")
                if body:
                    print(f"      body: {body[:300]}")
            return
    print("等超时了，稍后用 tools/rpa_steps_all.py 看回执")


if __name__ == "__main__":
    main()
