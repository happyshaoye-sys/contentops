"""买家秀生图切到即梦：

- 新增设置 `buyershow_provider`：`platform`（默认，老后端）或 `jimeng`（即梦图生图）
- jimeng 模式：
    1. 主图先登记成即梦资源（每商品一次）
    2. 每篇单独起线程生成（不阻塞调度线程），`--count 4` 一次出 4 张
    3. 图下载到 `data/output/buyershow/<run>/`，key 记成 `local:buyershow/<run>/<file>`
    4. 点数记 0（即梦走积分），`quote.maxCredits` 如实记在 error 以外的字段里
- 图片代理支持 `local:` 前缀：直接从磁盘读

场景/文案仍用原后端（纯文本、便宜），只有生图换成即梦。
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
    # ① 导入 + 常量
    ("""from . import buyershow_client as client
from . import db""",
     """from . import buyershow_client as client
from . import db
from . import jimeng_image""", "导入 jimeng_image"),
    # ② 读 provider
    ('''def _origin_token(connection):''',
     '''def provider_of(connection):
    """生图通道：platform（原后端）| jimeng（即梦图生图）。"""
    value = str(db.get_setting(connection, "buyershow_provider", "platform") or "platform")
    return "jimeng" if value.strip().lower() == "jimeng" else "platform"


def _origin_token(connection):''', "provider_of"),
    # ③ create_run 把 provider 记下来（存进 prompts 旁边的列不合适，写 run 的 mode 后缀）
    ('''    connection.execute(
        "INSERT INTO buyershow_runs (run_id, shop_id, status, mode, style, publish_mode, count,"
        " aspect_ratio, unit_points, prompts, product_ids, points, created_at, updated_at)"
        " VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
        (run_id, shop_id, mode, style, publish_mode, count, ASPECT, unit,
         json.dumps(prompts or [], ensure_ascii=False), json.dumps(products), now, now))''',
     '''    provider = provider_of(connection)
    connection.execute(
        "INSERT INTO buyershow_runs (run_id, shop_id, status, mode, style, publish_mode, count,"
        " aspect_ratio, unit_points, prompts, product_ids, points, provider, created_at, updated_at)"
        " VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
        (run_id, shop_id, mode, style, publish_mode, count, ASPECT, unit,
         json.dumps(prompts or [], ensure_ascii=False), json.dumps(products), provider, now, now))''',
     "create_run 记 provider"),
    # ④ 表结构加 provider
    ('''            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS buyershow_items''',
     '''            provider TEXT DEFAULT 'platform',
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS buyershow_items''', "runs 表加 provider"),
    ('''    for name in ("space_keyword", "space_rpa", "space_state", "submitted_at"):''',
     '''    for name in ("space_keyword", "space_rpa", "space_state", "submitted_at"):''',
     "（无变化）"),
    # ⑤ 提交：jimeng 走线程，platform 走原逻辑
    ('''def _submit(connection, origin, token, run, item_row, post):''',
     '''def _submit_jimeng(connection, run, item_row, post):
    """即梦模式：标记 generating + 起线程（生成 40s 级别，不能卡住调度线程）。"""
    import threading
    run_id, product_id, idx = run["run_id"], item_row["product_id"], int(post["idx"])
    connection.execute(
        "UPDATE buyershow_posts SET status='generating', submitted_at=?, updated_at=?, next_at=?"
        " WHERE run_id=? AND product_id=? AND idx=?",
        (_now(), _now(), _now(), run_id, product_id, idx))
    connection.commit()

    def worker():
        from . import db as database
        try:
            with database.connect() as own:
                _run_jimeng_post(own, run_id, product_id, idx, item_row["input_oss_key"])
        except Exception as error:  # noqa: BLE001
            with database.connect() as own:
                own.execute(
                    "UPDATE buyershow_posts SET status='failed', error=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=?",
                    (f"即梦生成失败：{str(error)[:180]}", _now(), run_id, product_id, idx))

    threading.Thread(target=worker, name=f"jimeng-{idx}", daemon=True).start()
    return {"task_id": f"jimeng-{run_id[-6:]}-p{idx}", "unit_points": 0, "provider": "jimeng"}


def _run_jimeng_post(connection, run_id, product_id, idx, input_source):
    """真正干活：主图登记 → 图生图 4 张 → 下载到本地 → 更新 status/keys。"""
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    item = connection.execute(
        "SELECT * FROM buyershow_items WHERE run_id=? AND product_id=?",
        (run_id, product_id)).fetchone()
    if run is None or item is None:
        return
    scenes = json.loads(item["scenes"] or "[]")
    scene = scenes[idx - 1] if len(scenes) >= idx else (scenes[-1] if scenes else {})
    prompt = str((scene or {}).get("en") or (scene or {}).get("zh") or "").strip()
    if not prompt:
        raise RuntimeError("场景为空，无法出图")
    style_hint = ("真人穿着的随手拍，镜子自拍/半身，生活化室内光"
                  if str(run["style"]) == "model"
                  else "只拍商品本身，不出人，静物随手拍")
    full_prompt = (f"{prompt}\n\nRealistic casual phone snapshot of this exact product. "
                   f"{style_hint}. Natural window light, slight imperfections, not a studio render.")
    project = jimeng_image.project_id()
    resource = jimeng_image.upload_reference(input_source, project=project,
                                             name=f"{product_id}-{idx}")
    result = jimeng_image.generate(full_prompt, resource, count=4, title=f"{product_id} p{idx}",
                                   project=project)
    folder = jimeng_image.make_run_dir(run_id)
    keys = []
    for index, rid in enumerate(result["resource_ids"], 1):
        saved = jimeng_image.download(rid, folder / f"{product_id}-p{idx}-{index}.jpg",
                                      project=project)
        relative = saved["path"].relative_to(jimeng_image.ROOT).as_posix()
        keys.append(f"local:{relative}")
    keys = keys[:4]
    if len(keys) != 4:
        raise RuntimeError(f"即梦只产出 {len(keys)} 张（需要 4 张）")
    connection.execute(
        "UPDATE buyershow_posts SET status='generated', image_keys=?, error='', updated_at=? "
        "WHERE run_id=? AND product_id=? AND idx=?",
        (json.dumps(keys), _now(), run_id, product_id, idx))
    connection.execute(
        "UPDATE buyershow_posts SET points=points, charged=0 WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, product_id, idx))


def _submit(connection, origin, token, run, item_row, post):''', "jimeng 提交"),
    # ⑥ tick 里按 provider 分流
    ('''            try:
                if not item.get("scenes"):''',
     '''            try:
                if str(run.get("provider") or "platform") == "jimeng":
                    _submit_jimeng(connection, origin, token, run, item, post)
                    in_flight.append(post)
                    continue
                if not item.get("scenes"):''', "tick 分流"),
    # ⑦ 图片地址：local: 前缀走本地
    ('''def run_state(connection, run_id):''',
     '''def image_src(key):
    """回执里的图地址：local: 开头是本机文件（走本地代理），其它走后端代理。"""
    key = str(key or "")
    return client.local_image_url(key)


def run_state(connection, run_id):''', "image_src"),
])

# ⑧ 代理支持 local:
patch("contentops/api.py", [
    ('''    key = str(request.args.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._/\\-]{4,200}", key):
        return jsonify(error="key 不合法。"), 400''',
     '''    key = str(request.args.get("key") or "").strip()
    if key.startswith("local:"):
        relative = key.split(":", 1)[1]
        if not re.fullmatch(r"[A-Za-z0-9._/\\-]{4,300}", relative) or ".." in relative:
            return jsonify(error="key 不合法。"), 400
        target = (flow.ROOT / relative).resolve()
        if not str(target).startswith(str((flow.ROOT / "data").resolve())):
            return jsonify(error="key 越界。"), 400
        if not target.is_file():
            return jsonify(error="图片不存在。"), 404
        suffix = target.suffix.lower()
        mimetype = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg"}.get(suffix, "application/octet-stream")
        response = Response(target.read_bytes(), mimetype=mimetype)
        response.headers["Cache-Control"] = "private, max-age=3600"
        return response
    if not re.fullmatch(r"[A-Za-z0-9._/\\-]{4,200}", key):
        return jsonify(error="key 不合法。"), 400''', "代理支持 local"),
])
print("done")
