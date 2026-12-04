"""① 修 topics 解析：后端返回的是字符串（"#显瘦 #阔腿"），按字符拆成了 ["#","显"...]。
② 加「重新核对上传」：enqueue 一个 verify_only 的空间回查；回查成功后把该篇翻成 space_ready。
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


patch("contentops/buyershow_client.py", [
    ("""        out.append({
            "title": str(item.get("title") or "")[:60],
            "body": str(item.get("body") or "")[:1000],
            "topics": [str(tag)[:40] for tag in (item.get("topics") or [])][:10],
        })""",
     """        raw_topics = item.get("topics")
        if isinstance(raw_topics, list):
            topics = [str(tag).strip()[:40] for tag in raw_topics if str(tag).strip()][:10]
        elif isinstance(raw_topics, str):
            # 后端给的是字符串（"#显瘦牛仔裤 #阔腿"）：按 # 切，别按字符切
            topics = [tag.strip()[:40] for tag in raw_topics.replace("#", " #").split()
                      if tag.strip() and tag.strip() != "#"][:10]
        else:
            topics = []
        out.append({
            "title": str(item.get("title") or "")[:60],
            "body": str(item.get("body") or "")[:1000],
            "topics": topics,
        })""", "topics 解析"),
])

patch("contentops/engine.py", [
    ("""def finish_buyershow_space_upload(connection, row, result):
    state = str((result or {}).get("state") or "failed")""",
     """def enqueue_buyershow_space_verify(connection, shop_id, keyword, expect=4):
    \"\"\"买家秀：只读回查图片空间里某关键词有没有 N 张（不上传、不扣点）。\"\"\"
    payload = {"module": "content", "shop_id": shop_id, "keyword": str(keyword),
               "urls": ["x"] * int(expect), "names": [], "verify_only": True}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_space_upload', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 重新核对上传", "排队", detail=str(keyword))
    return rpa_id


def finish_buyershow_space_upload(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    if state == "ok" and facts.get("keyword"):
        # 只读回查成功 → 把等着的篇翻成 space_ready（之前误判上传失败的就能救回来）
        connection.execute(
            "UPDATE buyershow_posts SET publish='space_ready', space_state='verified', error='',"
            " updated_at=? WHERE space_keyword=? AND publish IN ('uploading','upload_failed')",
            (db.now(), str(facts["keyword"])))""", "回查翻状态"),
])

patch("contentops/api.py", [
    ('''@bp.post("/api/buyershow/mark")''',
     '''@bp.post("/api/buyershow/reverify")
def buyershow_reverify():
    """重新核对某篇的图片空间上传（只读，不扣点）。"""
    payload = json_payload()
    keyword = str(payload.get("keyword") or "").strip()
    if not keyword:
        return jsonify(error="需要 keyword（图片空间搜索关键词）。"), 400
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        rpa_id = engine.enqueue_buyershow_space_verify(connection, shop, keyword,
                                                       int(payload.get("expect") or 4))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message=f"已排队只读回查：{keyword}")


@bp.post("/api/buyershow/mark")''', "reverify 路由"),
])
print("done")
