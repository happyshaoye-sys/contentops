"""接入第一步：让执行端读 ps_token 并回传中台（后续所有生图调用用中台持 token 直连）。

新增队列动作 buyershow_token：chrome.cookies.get → 顺便打一次 /api/me 校验 → 回执。
"""

import io
import json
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


# ① manifest 加后端域权限
manifest = pathlib.Path("product-page-extension/manifest.json")
data = json.loads(manifest.read_text(encoding="utf-8"))
hosts = data["host_permissions"]
for origin in ("https://app.petermiao1996.top/*",):
    if origin not in hosts:
        hosts.append(origin)
manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("  ✓ manifest host_permissions +app.petermiao1996.top")

# ② 扩展：分发 + 实现
patch("product-page-extension/background.js", [
    ("""  if (item.action === "materials_cleanup") {""",
     """  if (item.action === "buyershow_token") {
    await runBuyershowToken(item, config, payload);
    return;
  }
  if (item.action === "materials_cleanup") {""", "分发"),
    ("""/** 素材库清理：「我的图片/视频 → 视频」里删掉同名前缀的多余副本（保留 keep 里那几条）。 */""",
     '''/** 买家秀：读平台 token（ps_token cookie）并回传中台，后续生图由中台直连后端。
 *  顺便打一次 /api/me 验证 token 与额度，回执里带上余额与单价。 */
async function runBuyershowToken(item, config, payload) {
  const origin = String(payload.origin || "https://app.petermiao1996.top").replace(/\\/$/, "");
  try {
    const cookie = await chrome.cookies.get({url: `${origin}/`, name: "ps_token"}).catch(() => null);
    if (!cookie || !cookie.value) {
      await report(config, item.rpa_id, {
        state: "failed", error_type: "buyershow_no_token",
        message: `浏览器里没有 ${origin} 的 ps_token，请先在浏览器登录素材大师`,
        facts: {origin},
      });
      return;
    }
    let me = null;
    let meError = "";
    try {
      const response = await fetch(`${origin}/api/me`, {
        headers: {Authorization: `Bearer ${cookie.value}`}, credentials: "omit",
      });
      const body = await response.text();
      if (response.ok) {
        const parsed = JSON.parse(body || "{}");
        me = {
          balance: Number(parsed.balance_points) || 0,
          unit_points: Number(parsed.buyer_show_grid4_points) || 4,
          unlimited: Boolean(parsed.unlimited),
        };
      } else {
        meError = `HTTP ${response.status} ${body.slice(0, 120)}`;
      }
    } catch (error) {
      meError = String(error.message || error).slice(0, 120);
    }
    await report(config, item.rpa_id, {
      state: me ? "ok" : "failed",
      error_type: me ? "" : "buyershow_token_invalid",
      message: me
        ? `已读到 token（余额 ${me.balance} 点，单价 ${me.unit_points} 点/篇）`
        : `读到 token 但 /api/me 校验失败：${meError}`,
      facts: {origin, token: cookie.value, me, me_error: meError,
        domain: cookie.domain || "", expires: cookie.expirationDate || 0},
    });
  } catch (error) {
    await report(config, item.rpa_id, {
      state: "failed", error_type: "buyershow_token_failed",
      message: `读 token 失败：${String(error.message || error).slice(0, 160)}`,
    });
  }
}

/** 素材库清理：「我的图片/视频 → 视频」里删掉同名前缀的多余副本（保留 keep 里那几条）。 */''',
     "实现"),
])

# ③ engine：入队 + 收尾
patch("contentops/engine.py", [
    ("""def enqueue_materials_cleanup(connection, shop_id, prefix, keep=(), dry_run=False, max_delete=10):""",
     '''def enqueue_buyershow_token(connection, shop_id, origin=""):
    """买家秀：让执行端把平台 token 读回来（一次性，几秒完成）。"""
    payload = {"module": "content", "shop_id": shop_id, "origin": str(origin or "")}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_token', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 读取平台 token", "排队", detail=origin or "默认 origin")
    return rpa_id


def finish_buyershow_token(connection, row, result):
    """成功就把 token 与额度写进 settings，后面生图直接复用。"""
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:12000], db.now(),
                        row["rpa_id"]))
    if state == "ok" and facts.get("token"):
        me = facts.get("me") or {}
        _put_settings(connection, {
            "buyershow_token": str(facts["token"]),
            "buyershow_origin": str(facts.get("origin") or ""),
            "buyershow_unit_points": str(int(me.get("unit_points") or 4)),
            "buyershow_balance": str(int(me.get("balance") or 0)),
            "buyershow_token_at": db.now(),
        })
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 读取平台 token",
           "成功" if state == "ok" else "失败",
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_materials_cleanup(connection, shop_id, prefix, keep=(), dry_run=False, max_delete=10):''',
     "enqueue/finish"),
    ("""    if row["action"] == "materials_cleanup":""",
     """    if row["action"] == "buyershow_token":
        return finish_buyershow_token(connection, dict(row), result)
    if row["action"] == "materials_cleanup":""", "分发"),
])

# ④ api 路由
patch("contentops/api.py", [
    ("""@bp.post("/api/content/materials-cleanup")""",
     '''@bp.post("/api/buyershow/token")
def buyershow_token_refresh():
    """让执行端读一次平台 ps_token（中台持有后所有生图调用都由中台直连后端）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        rpa_id = engine.enqueue_buyershow_token(connection, shop, str(payload.get("origin") or ""))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message="已排队：从浏览器读取素材大师 token")


@bp.post("/api/content/materials-cleanup")''',
     "路由"),
])
print("done")
