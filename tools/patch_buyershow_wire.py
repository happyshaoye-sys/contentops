"""把买家秀接进中台：engine.tick 里推进流水线 + API 路由。

- engine.tick 末尾调用 buyershow.tick(connection)（不让它影响 RPA 派单，包 try/except）
- 路由：POST /api/buyershow/start、GET /api/buyershow/state、POST /api/buyershow/review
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


# ① engine：导入 + tick 钩子
patch("contentops/engine.py", [
    ("from . import const, db", "from . import buyershow, const, db", "导入"),
    ("""def worker(stop_event=None):
    while not (stop_event and stop_event.is_set()):
        try:
            with db.connect() as connection:
                busy = tick(connection)""",
     """def worker(stop_event=None):
    while not (stop_event and stop_event.is_set()):
        try:
            with db.connect() as connection:
                busy = tick(connection)
                try:
                    # 买家秀流水线：轮询出图任务 / 补位建单；失败不影响 RPA 派单
                    busy = buyershow.tick(connection) or busy
                except Exception:  # noqa: BLE001
                    LOGGER.error("买家秀流水线异常\\n%s", traceback.format_exc())""",
     "tick 钩子"),
])

# ② API 路由
patch("contentops/api.py", [
    ("""@bp.post("/api/buyershow/token")""",
     '''@bp.post("/api/buyershow/start")
def buyershow_start():
    """开一批买家秀：直接由中台调平台后端出图（不经过浏览器）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    products = payload.get("products") or []
    if not isinstance(products, list) or not products:
        return jsonify(error="products 至少要有一项：{product_id, image}。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.create_run(
                connection, shop, products,
                count=int(payload.get("count") or 4),
                style=str(payload.get("style") or "product"),
                publish_mode=str(payload.get("publish_mode") or "review"),
                prompts=payload.get("prompts") or [],
                mode=str(payload.get("mode") or "free"))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.get("/api/buyershow/state")
def buyershow_state():
    run_id = str(request.args.get("run_id") or "")
    with db.connect() as connection:
        if not run_id:
            rows = [dict(row) for row in connection.execute(
                "SELECT run_id, status, mode, style, publish_mode, count, points, product_ids,"
                " created_at, updated_at FROM buyershow_runs ORDER BY created_at DESC LIMIT 20")]
            return jsonify(ok=True, runs=rows)
        state = buyershow.state(connection, run_id)
    if state is None:
        return jsonify(error="批次不存在。"), 404
    return jsonify(ok=True, **state)


@bp.post("/api/buyershow/review")
def buyershow_review():
    """审核：publish（按勾选发布）/ discard（这批不发）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    action = str(payload.get("action") or "publish")
    if not run_id:
        return jsonify(error="缺少 run_id。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.review(connection, run_id, action,
                                      selected=payload.get("selected") or [],
                                      picks=payload.get("picks") or {})
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/buyershow/token")''', "路由"),
])
print("done")
