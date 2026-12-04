"""诊断：用浏览器登录态直接打淘宝 h5api 拉商品详情（不需要开放平台授权）。

用法：python tools/mtop_probe.py [商品ID]
"""

import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "1090506359491"
SHOP = "basichouse_jituan"


def main():
    payload = {"module": "content", "shop_id": SHOP, "product_id": PRODUCT}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'mtop_probe', ?, 'queued', NULL, '', '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()
    print("已排队：", rpa_id)
    deadline = time.time() + 300
    while time.time() < deadline:
        time.sleep(4)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            facts = data.get("facts") or {}
            lines = [f"state={data.get('state')}", f"message={data.get('message')}", "-" * 40]
            for step in facts.get("steps") or []:
                lines.append(("OK " if step.get("ok") else "NO ")
                             + f"{step.get('name')}: {step.get('detail')}")
            best = facts.get("best") or {}
            if best:
                lines.append("-" * 40)
                lines.append(f"首选接口 {best.get('api')} v{best.get('version')}｜"
                             f"标题「{best.get('title')}」")
                lines.append("主图：" + " ".join((best.get("images") or [])[:6]))
            out = ROOT / "data" / f"_mtop_{rpa_id[:8]}.txt"
            out.write_text("\n".join(lines), encoding="utf-8")
            print("状态:", row["status"], "|", str(data.get("message"))[:140])
            print("明细写到", out)
            return
    print("超时")


if __name__ == "__main__":
    main()
