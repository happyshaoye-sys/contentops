"""协议通道发搜推图文：**不开标签页**，直接 mtop 发布。

前提：这批图已经在「图片空间」里，并且文件名带关键词前缀（现在光合发布也会这么命名）。
图片上传（stream-upload）在 Service Worker 里会被风控拦（x5sec），所以协议通道只发已有图。

用法：
    python tools/soutui_api_publish.py                          # 自检（不提交），默认本批第 1 篇
    python tools/soutui_api_publish.py <run_id> <pid> <idx>
    python tools/soutui_api_publish.py <run_id> <pid> <idx> --publish   # 真发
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

DEFAULT_RUN = "bs-1796185061-3987267d"
DEFAULT_PID = "1014417112783"
DEFAULT_IDX = 1


def main():
    args = [item for item in sys.argv[1:] if not item.startswith("--")]
    run_id = args[0] if len(args) > 0 else DEFAULT_RUN
    product = args[1] if len(args) > 1 else DEFAULT_PID
    idx = int(args[2]) if len(args) > 2 else DEFAULT_IDX
    confirm = "--publish" in sys.argv

    with db.connect() as connection:
        post = connection.execute(
            "SELECT title, body, space_keyword, pick FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", (run_id, product, idx)).fetchone()
        if post is None:
            print("没有这一篇")
            return 1
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        shop = str(dict(run)["shop_id"]) if run is not None else "basichouse_jituan"
        prefix = str(post["space_keyword"] or "").strip() or engine.soutui_upload_keyword(
            run_id, product, idx)
        payload = {"module": "content", "shop_id": shop, "product_id": str(product),
                   "title": str(post["title"] or "")[:20],
                   "caption": str(post["body"] or "")[:1000],
                   "file_prefix": prefix, "need": 4, "confirm": confirm,
                   "buyershow": {"run_id": run_id, "product_id": str(product), "idx": idx}}
        rpa_id = uuid4().hex
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_api_publish', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
        connection.commit()
    engine.wake()
    print(f"已排队协议发布（{'真发' if confirm else '自检'}）：{rpa_id[:8]}"
          f"｜商品 {product} 第 {idx} 篇｜关键词 {prefix}")
    deadline = time.time() + 300
    while time.time() < deadline:
        time.sleep(4)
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
        request_data = facts.get("request") or {}
        if request_data:
            out.append("request: " + json.dumps(request_data, ensure_ascii=False)[:2500])
        path = ROOT / "data" / f"_apipub_{rpa_id[:8]}.txt"
        path.write_text("\n".join(out), encoding="utf-8")
        print("状态:", row["status"], "|", data.get("message"))
        print("明细写到", path)
        return 0
    print("超时")
    return 0


if __name__ == "__main__":
    sys.exit(main())
