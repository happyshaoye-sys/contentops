"""买家秀「半自动定稿」闭环（review 模式，与素材大师一致）：

- 图已进图片空间（关键词 种草<run6>p<idx>）、文案已生成 → 人审后手动发布
- 中台提供：复制文案、标记已发布（记回执），把 publish 状态推到 published
"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


patch("contentops/buyershow.py", [
    ('''def run_state(connection, run_id):''',
     '''def mark_published(connection, run_id, product_id, idx, note=""):
    """人审后手动发布完成：记回执，publish → published。"""
    ensure_tables(connection)
    row = connection.execute(
        "SELECT status, space_keyword FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, product_id, idx)).fetchone()
    if row is None:
        raise ValueError("这一篇不存在")
    if row["status"] != "generated":
        raise ValueError(f"这一篇还没出图（status={row['status']}）")
    connection.execute(
        "UPDATE buyershow_posts SET publish='published', space_state=?, error='', updated_at=? "
        "WHERE run_id=? AND product_id=? AND idx=?",
        (str(note or "人工确认已发布")[:200], _now(), run_id, product_id, idx))
    left = connection.execute(
        "SELECT COUNT(*) AS n FROM buyershow_posts WHERE run_id=? AND publish NOT IN "
        "('published','discarded')", (run_id,)).fetchone()["n"]
    if not left:
        connection.execute("UPDATE buyershow_runs SET status='published', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
    db.log(connection, "basichouse_jituan", "rpa", "买家秀 · 标记已发布", "成功",
           detail=f"{run_id} 第{idx}篇 {row['space_keyword'] or ''}")
    return {"ok": True, "run_id": run_id, "product_id": product_id, "idx": idx, "remaining": left}


def run_state(connection, run_id):''', "mark_published"),
])

patch("contentops/api.py", [
    ('''@bp.post("/api/buyershow/review")''',
     '''@bp.post("/api/buyershow/mark")
def buyershow_mark():
    """审核人确认已在平台发布成功 → 记回执（review 模式的收尾动作）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.mark_published(connection, run_id, product_id, idx,
                                              str(payload.get("note") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(**result)


@bp.post("/api/buyershow/review")''', "mark 路由"),
])
print("done")
