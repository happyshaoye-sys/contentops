"""诊断「发布素材」下拉：逐个候选元素悬停/点击，抓新增元素与浮层。

用法：python tools/soutui_menu.py
"""

import io
import json
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402


def main():
    shop = "basichouse_jituan"
    payload = {"module": "content", "shop_id": shop,
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_menu', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队下拉诊断：", rpa_id)
    deadline = time.time() + 300
    while time.time() < deadline:
        time.sleep(5)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            print("状态:", row["status"], "|", str(data.get("message"))[:120])
            facts = data.get("facts") or {}
            out = __import__("pathlib").Path(
                r"E:\06-运营\小插件\内容管理看板\data") / f"_menu_{rpa_id[:8]}.txt"
            lines = []
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            out.write_text("\n".join(lines), encoding="utf-8")
            print("明细写到", out)
            return
    print("超时")


if __name__ == "__main__":
    main()
