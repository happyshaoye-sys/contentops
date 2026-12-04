"""取证：把「搜推发图文」的发布接口整包抓下来（为「不开标签页走协议发布」做准备）。

做法：正常跑到点「确认」那一步，但把**关联商品换成假 ID**（`--link 0`），
平台会拒掉这次发布（商品不存在），我们只拿请求包体 + 响应，不会真的发出去。

用法：
    python tools/soutui_capture.py                        # 默认拿本批第 1 篇当靶子
    python tools/soutui_capture.py <run_id> <pid> <idx>
    python tools/soutui_capture.py --link 1              # 换假商品 ID
"""

import io
import json
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

DEFAULT_RUN = "bs-1796185061-3987267d"
DEFAULT_PID = "1085430147946"
DEFAULT_IDX = 1
FAKE_LINK = "1"
URL = ("https://myseller.taobao.com/home.htm/material-center"
       "/material-management?tab=recommend")


def decode_mtop(post_data):
    """data=<urlencoded json> → 里外两层 JSON 都解开。"""
    try:
        values = parse_qs(str(post_data or ""), keep_blank_values=True)
        data = (values.get("data") or [""])[0]
        outer = json.loads(data) if data else {}
        inner = outer.get("request") if isinstance(outer, dict) else None
        if isinstance(inner, str):
            try:
                outer["request"] = json.loads(inner)
            except ValueError:
                pass
        return outer
    except (ValueError, TypeError):
        return str(post_data or "")[:200]


def main():
    args = [item for item in sys.argv[1:] if not item.startswith("--")]
    run_id = args[0] if len(args) > 0 else DEFAULT_RUN
    product = args[1] if len(args) > 1 else DEFAULT_PID
    idx = int(args[2]) if len(args) > 2 else DEFAULT_IDX
    link = FAKE_LINK
    for index, item in enumerate(sys.argv):
        if item == "--link" and index + 1 < len(sys.argv):
            link = sys.argv[index + 1]

    with db.connect() as connection:
        post = connection.execute(
            "SELECT image_keys, title, body FROM buyershow_posts WHERE run_id=?"
            " AND product_id=? AND idx=?", (run_id, product, idx)).fetchone()
        if post is None:
            print("没有这一篇")
            return 1
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        shop = str(dict(run)["shop_id"]) if run is not None else "basichouse_jituan"
        keyword = engine.soutui_upload_keyword(run_id, product, idx)
        paths = []
        root = Path(db.DATA).resolve().parent
        for key in json.loads(post["image_keys"] or "[]"):
            text = str(key or "")
            if text.startswith("local:"):
                target = (root / text.split(":", 1)[1]).resolve()
                if target.is_file():
                    paths.append(str(target))
        paths, note = engine.compress_for_upload(
            paths, f"{run_id}-{product}-p{idx}", max_side=1440, quality=88,
            name_prefix=keyword)
        print("压缩：", note)
        payload = {"module": "content", "shop_id": shop, "product_id": link,
                   "form": "image", "image_paths": paths, "local_keyword": keyword,
                   "local_upload": True, "space_keyword": "",
                   "title": str(post["title"] or "")[:20],
                   "caption": str(post["body"] or "")[:1000],
                   "confirm": True, "capture_api": True, "reload_first": True,
                   "buyershow": {"run_id": run_id, "product_id": product, "idx": idx},
                   "url": URL}
        rpa_id = uuid4().hex
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_image', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
        connection.commit()
    engine.wake()
    print(f"已排队取证（假关联商品 {link}，不会真发布）：{rpa_id}")
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                                     (rpa_id,)).fetchone()
        if row["status"] not in ("done", "failed"):
            continue
        data = json.loads(row["result"] or "{}")
        facts = data.get("facts") or {}
        out = [f"status={row['status']} state={data.get('state')}",
               f"message={data.get('message')}", "-" * 60]
        for step in facts.get("steps") or []:
            out.append(("OK " if step.get("ok") else "NO ")
                       + f"{step.get('name')}: {step.get('detail')}")
        out.append("=" * 60)
        for trace in facts.get("traces") or []:
            api = trace.get("api") or trace.get("url", "")[:70]
            decoded = decode_mtop(trace.get("postData"))
            out.append(f"[{trace.get('method')}] {api} status={trace.get('status')}")
            if trace.get("postData"):
                out.append("  URL: " + str(trace.get("url"))[:600])
                out.append("  POST: " + json.dumps(decoded, ensure_ascii=False)[:4000])
            if trace.get("response"):
                out.append("  RESP: " + str(trace.get("response"))[:1500])
            out.append("-" * 60)
        path = ROOT / "data" / f"_capture_{rpa_id[:8]}.txt"
        path.write_text("\n".join(out), encoding="utf-8")
        print("状态:", row["status"], "| 明细写到", path)
        return 0
    print("超时")
    return 0


if __name__ == "__main__":
    sys.exit(main())
