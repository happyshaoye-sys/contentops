"""把「审核通过 → 图片空间上传」串起来：

- buyershow_posts 增列：space_keyword / space_rpa / space_state
- review(publish)：按勾选给每篇算关键词（种草<run6>p<idx>）、排队执行端上传
- tick()：轮询上传任务回执，成功 → publish='space_ready'，失败 → 'upload_failed'
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PATH = pathlib.Path("contentops/buyershow.py")
text = PATH.read_text(encoding="utf-8")


def sub(old, new, label):
    global text
    assert old in text, f"锚点没找到：{label}"
    text = text.replace(old, new, 1)
    print(f"  ✓ {label}")


# ① 补列
sub('''        CREATE INDEX IF NOT EXISTS idx_buyershow_posts_status
            ON buyershow_posts (run_id, status);
    """''',
    '''        CREATE INDEX IF NOT EXISTS idx_buyershow_posts_status
            ON buyershow_posts (run_id, status);
    """)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(buyershow_posts)")}
    for name in ("space_keyword", "space_rpa", "space_state"):
        if name not in columns:
            connection.execute(f"ALTER TABLE buyershow_posts ADD COLUMN {name} TEXT DEFAULT ''")''',
    "补列")

# ② review：排队上传
sub('''    for row in chosen:
        pick = (picks or {}).get(f"{row['product_id']}:{row['idx']}")
        if pick is not None:
            if len(set(pick)) < 3:
                raise ValueError("每篇至少保留 3 张图")
            connection.execute(
                "UPDATE buyershow_posts SET pick=?, publish='ready', updated_at=? "
                "WHERE run_id=? AND product_id=? AND idx=?",
                (json.dumps(sorted({int(value) for value in pick})), _now(),
                 run_id, row["product_id"], row["idx"]))
        else:
            connection.execute(
                "UPDATE buyershow_posts SET publish='ready', updated_at=? "
                "WHERE run_id=? AND product_id=? AND idx=?",
                (_now(), run_id, row["product_id"], row["idx"]))''',
    '''    origin, _token = _origin_token(connection)
    short = str(run_id).replace("bs-", "")[-6:]
    queued = []
    for row in chosen:
        pick = (picks or {}).get(f"{row['product_id']}:{row['idx']}")
        images = json.loads(row.get("image_keys") or "[]")
        if pick is not None:
            if len(set(pick)) < 3:
                raise ValueError("每篇至少保留 3 张图")
            images = [images[int(value)] for value in sorted({int(value) for value in pick})
                      if 0 <= int(value) < len(images)]
        if len(images) != 4:
            raise ValueError(f"第 {row['idx']} 篇按勾选剩 {len(images)} 张，发布要 4 张")
        keyword = f"种草{short}p{row['idx']}"
        urls = [client.image_url(origin, key) + "?raw=1" for key in images]
        names = [f"{keyword}-{index}.jpg" for index in range(1, len(images) + 1)]
        from . import engine as engine_module
        rpa_id = engine_module.enqueue_buyershow_space_upload(
            connection, run["shop_id"], keyword, urls, names)
        connection.execute(
            "UPDATE buyershow_posts SET pick=?, publish='uploading', space_keyword=?,"
            " space_rpa=?, space_state='queued', updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            (json.dumps(sorted({int(value) for value in (pick or [0, 1, 2, 3])})), keyword,
             rpa_id, _now(), run_id, row["product_id"], row["idx"]))
        queued.append({"product_id": row["product_id"], "idx": row["idx"],
                       "keyword": keyword, "rpa_id": rpa_id})''', "排队上传")

sub('''    connection.execute("UPDATE buyershow_runs SET status='reviewed', updated_at=? WHERE run_id=?",
                       (_now(), run_id))
    return {"ok": True, "action": "publish", "queued": len(chosen)}''',
    '''    connection.execute("UPDATE buyershow_runs SET status='reviewed', updated_at=? WHERE run_id=?",
                       (_now(), run_id))
    return {"ok": True, "action": "publish", "queued": len(chosen), "uploads": queued}''',
    "返回值")

# ③ tick：轮询上传回执
sub('''def tick(connection):
    """推进所有 running 的买家秀批次；返回是否有活干（供调度线程决定等待时长）。"""
    ensure_tables(connection)''',
    '''def _follow_uploads(connection):
    """把「等上传」的篇跟上传任务回执对齐。"""
    rows = connection.execute(
        "SELECT * FROM buyershow_posts WHERE publish='uploading' AND space_rpa<>'' LIMIT 40").fetchall()
    for post in rows:
        job = connection.execute(
            "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (post["space_rpa"],)).fetchone()
        if job is None or job["status"] in ("queued", "claimed"):
            continue
        state = ""
        detail = ""
        try:
            payload = json.loads(job["result"] or "{}")
            state = str(payload.get("state") or "")
            detail = str(payload.get("message") or "")[:200]
        except json.JSONDecodeError:
            detail = "回执解析失败"
        good = job["status"] == "done" and state == "ok"
        connection.execute(
            "UPDATE buyershow_posts SET publish=?, space_state=?, error=?, updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            ("space_ready" if good else "upload_failed",
             job["status"], "" if good else detail or state or job["status"], _now(),
             post["run_id"], post["product_id"], post["idx"]))


def tick(connection):
    """推进所有 running 的买家秀批次；返回是否有活干（供调度线程决定等待时长）。"""
    ensure_tables(connection)
    try:
        _follow_uploads(connection)
    except Exception:  # noqa: BLE001
        pass''', "轮询上传")

PATH.write_text(text, encoding="utf-8")
print("done")
