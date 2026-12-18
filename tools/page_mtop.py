"""诊断：在素材中心页面里用页面自带的 lib.mtop 打任意 mtop 接口（只读）。

用法：
    python tools/page_mtop.py mtop.taobao.feeds.item.category.query '{"source":"qn_material_center"}'
    python tools/page_mtop.py mtop.taobao.feeds.material.item.list \
        '{"pageNo":1,"pageSize":10,"scene":"material_center","condition":"{\"itemIds\":[\"1101595318882\"]}","orderBys":"","source":"qn_material_center"}'

第二个参数是 data（JSON），不传就是 {}。结果打在屏幕上，也留在 rpa_queue 回执里。
"""

import io
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

SHOP = "basichouse_jituan"


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    api = sys.argv[1]
    data = {}
    if len(sys.argv) > 2:
        raw = sys.argv[2]
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        try:
            data = json.loads(raw)
        except ValueError:
            raise SystemExit(
                "data 不是合法 JSON。PowerShell 会把双引号吃掉，改用文件：\n"
                "  先把 data 存成文件（UTF-8），再写：python tools/page_mtop.py <api> @data.json\n"
                f"  收到的参数是：{raw!r}")
        if not isinstance(data, dict):
            raise SystemExit("data 必须是 JSON 对象")
    with db.connect() as connection:
        rpa_id = engine.enqueue_page_mtop(connection, SHOP, api, data)
    engine.wake()
    print("已排队：", rpa_id, "|", api)
    deadline = time.time() + 180
    while time.time() < deadline:
        time.sleep(3)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result, updated_at FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] not in ("queued", "claimed"):
            payload = json.loads(row["result"] or "{}")
            facts = payload.get("facts") or {}
            print("状态:", row["status"], "|", payload.get("message"))
            print("ret:", facts.get("ret"))
            text = facts.get("response") or ""
            try:
                parsed = json.loads(text)
                print(json.dumps(parsed, ensure_ascii=False, indent=1)[:6000])
            except ValueError:
                print(text[:2000])
            return 0
        print("  ...", row["status"], time.strftime("%H:%M:%S"))
    print("超时（扩展在线吗？领任务的代码有这个动作吗——要重载扩展）")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
