"""图片预览修复：中台加同源代理 /api/buyershow/image?key=...，并把回执里的图片地址改成本地代理。

原因：页面 CSP 是 img-src 'self' data: blob:，外域 https://app.petermiao1996.top 的图会被拦；
且直连需要 token。代理后同源、带 token、还能缓存。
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


# ① 客户端：加一个本地代理地址生成器
patch("contentops/buyershow_client.py", [
    ('''def image_url(origin, key):
    return origin.rstrip("/") + f"/api/image/{key}"''',
     '''def image_url(origin, key):
    return origin.rstrip("/") + f"/api/image/{key}"


def local_image_url(key):
    """走中台同源代理（页面 CSP 只允许 'self'，外域图会被拦）。"""
    from urllib.parse import quote
    return f"/api/buyershow/image?key={quote(str(key), safe='')}"''', "local_image_url"),
])

# ② 回执里换成代理地址
patch("contentops/buyershow.py", [
    ('''        post["image_urls"] = [client.image_url(origin, key) for key in (post["image_keys"] or [])]''',
     '''        post["image_urls"] = [client.local_image_url(key) for key in (post["image_keys"] or [])]''',
     "run_state 用代理"),
    ('''        item["image_urls"] = [client.image_url(origin, key) for key in keys]''',
     '''        item["image_urls"] = [client.local_image_url(key) for key in keys]''',
     "todo 用代理"),
])

# ③ 代理路由
patch("contentops/api.py", [
    ('''@bp.get("/api/buyershow/todo")''',
     '''@bp.get("/api/buyershow/image")
def buyershow_image():
    """同源图片代理：带 token 去后端取图，避开页面 CSP 的 img-src 'self' 限制。"""
    key = str(request.args.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._/\\-]{4,200}", key):
        return jsonify(error="key 不合法。"), 400
    with db.connect() as connection:
        origin = str(db.get_setting(connection, "buyershow_origin", "") or buyershow_client.DEFAULT_ORIGIN)
        token = str(db.get_setting(connection, "buyershow_token", "") or "")
    if not token:
        return jsonify(error="还没有平台 token。"), 409
    try:
        data = buyershow_client.image_bytes(origin.rstrip("/"), key)
    except buyershow_client.PlatformError as error:
        return jsonify(error=str(error)[:200]), 502
    mimetype = "image/png" if data[:8] == b"\\x89PNG\\r\\n\\x1a\\n" else "image/jpeg"
    response = app_response(data, mimetype)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


@bp.get("/api/buyershow/todo")''', "代理路由"),
])
print("done")
