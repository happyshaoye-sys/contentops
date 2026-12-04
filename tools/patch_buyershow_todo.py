"""买家秀待办：POST /api/buyershow/todo 返回「图已在图片空间、等人工发布」的篇。

供「发布中心」直接展示与处理（复制文案 / 标记已发布），让买家秀进到日常发布流里。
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
    ('''def mark_published(connection, run_id, product_id, idx, note=""):''',
     '''def todo(connection, limit=50):
    """待人工处理的篇：图已进图片空间（space_ready）或上传失败（upload_failed）。"""
    ensure_tables(connection)
    origin, _token = _origin_token(connection)
    rows = connection.execute(
        "SELECT p.run_id, p.product_id, p.idx, p.status, p.publish, p.space_keyword,"
        " p.space_state, p.title, p.body, p.topics, p.image_keys, p.error, p.updated_at,"
        " r.shop_id, r.status AS run_status"
        " FROM buyershow_posts p JOIN buyershow_runs r ON r.run_id = p.run_id"
        " WHERE p.publish IN ('space_ready', 'upload_failed')"
        " ORDER BY p.updated_at DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            keys = json.loads(item.get("image_keys") or "[]")
        except json.JSONDecodeError:
            keys = []
        try:
            item["topics"] = json.loads(item.get("topics") or "[]")
        except json.JSONDecodeError:
            item["topics"] = []
        item["image_urls"] = [client.image_url(origin, key) for key in keys]
        item["text"] = "\\n".join(part for part in [item.get("title") or "",
                                                    item.get("body") or "",
                                                    " ".join(item["topics"])] if part).strip()
        item.pop("image_keys", None)
        out.append(item)
    return {"count": len(out), "posts": out}


def mark_published(connection, run_id, product_id, idx, note=""):''', "todo()"),
])

patch("contentops/api.py", [
    ('''@bp.post("/api/buyershow/mark")''',
     '''@bp.get("/api/buyershow/todo")
def buyershow_todo():
    """待人工发布清单（图已在图片空间），供发布中心直接处理。"""
    with db.connect() as connection:
        data = buyershow.todo(connection, int(request.args.get("limit") or 50))
    return jsonify(ok=True, **data)


@bp.post("/api/buyershow/mark")''', "todo 路由"),
])
print("done")
