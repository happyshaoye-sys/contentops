"""实验：不开标签页，直接在扩展 Service Worker 里打图片空间的 stream-upload 上传接口。

用法：
    python tools/soutui_api_probe.py                     # 用本批第 1 篇的 2 张图试传
    python tools/soutui_api_probe.py <run_id> <pid> <idx>
    python tools/soutui_api_probe.py --folder 1194618650965830178
"""

import io
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

DEFAULT_RUN = "bs-1796185061-3987267d"
DEFAULT_PID = "1014417112783"
DEFAULT_IDX = 1
BASE = "http://127.0.0.1:18765"


def main():
    args = [item for item in sys.argv[1:] if not item.startswith("--")]
    run_id = args[0] if len(args) > 0 else DEFAULT_RUN
    product = args[1] if len(args) > 1 else DEFAULT_PID
    idx = int(args[2]) if len(args) > 2 else DEFAULT_IDX
    folder = ""
    for index, item in enumerate(sys.argv):
        if item == "--folder" and index + 1 < len(sys.argv):
            folder = sys.argv[index + 1]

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
        keys = [str(row) for row in json.loads(post["image_keys"] or "[]") if str(row).startswith("local:")]
        urls = [f"{BASE}/api/buyershow/image?key={quote(key, safe='')}" for key in keys[:2]]
        payload = {"module": "content", "shop_id": shop, "image_urls": urls,
                   "file_prefix": engine.soutui_upload_keyword(run_id, product, idx),
                   "folder_id": folder, "probe_mtop": "--mtop" in sys.argv}
        rpa_id = uuid4().hex
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_api_probe', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
        connection.commit()
    engine.wake()
    print(f"已排队上传接口实验：{rpa_id[:8]}（图 {len(urls)} 张）")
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
        out.append("folderId=" + str(facts.get("folderId")))
        for row in facts.get("mtop") or []:
            out.append(f"[{'OK ' if row.get('ok') else 'NO '}] {row.get('label')}"
                       f" ret={row.get('ret')} data={row.get('data')}")
            out.append(f"     → {row.get('body')}")
        for result in facts.get("results") or []:
            out.append(f"{result.get('name')} size={result.get('size')} ok={result.get('ok')}"
                       f" field={result.get('field')} fileId={result.get('fileId')}")
            for attempt in result.get("attempts") or []:
                out.append(f"   [{attempt.get('field')}] status={attempt.get('status')}"
                           f" → {str(attempt.get('text'))[:200]}")
        path = ROOT / "data" / f"_uprobe_{rpa_id[:8]}.txt"
        path.write_text("\n".join(out), encoding="utf-8")
        print("状态:", row["status"], "|", data.get("message"))
        print("明细写到", path)
        return 0
    print("超时")
    return 0


if __name__ == "__main__":
    sys.exit(main())
