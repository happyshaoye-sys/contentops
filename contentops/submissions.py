"""批量提报类模块（商机发现 / 新品运营）的候选池、提报台账与额度控制。

这两个模块不产出素材，动作是：
  商机发现：读取趋势卡片 → 选中趋势 → 打开提报抽屉 → 勾选可提报商品 → 批量提报 → 回查审核状态
  新品运营：查询可报名新品 → 条件校验（30 天窗口）→ 确认报名 → 回查报名结果
中台负责候选池、额度、去重、状态机与回查提醒；浏览器扩展负责页面上的读取与点击。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from . import const, db

STATUSES = ("candidate", "queued", "submitting", "submitted", "approved", "rejected", "needs_review", "failed")
STATUS_LABEL = {
    "candidate": "候选",
    "queued": "已排队",
    "submitting": "提报中",
    "submitted": "已提报待审核",
    "approved": "审核通过",
    "rejected": "已驳回",
    "needs_review": "需人工核对",
    "failed": "失败",
}
ITEM_ID = re.compile(r"[0-9]{6,20}")


def now() -> str:
    return db.now()


def _local_day(moment=None) -> str:
    moment = moment or datetime.now(timezone.utc)
    return (moment + timedelta(hours=8)).strftime("%Y-%m-%d")


def _day_start() -> str:
    local = datetime.now(timezone.utc) + timedelta(hours=8)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start - timedelta(hours=8)).isoformat(timespec="seconds")


# ------------------------------------------------------------------ 候选池
def upsert_candidates(connection, shop_id, module, rows, batch_id=""):
    """把扩展读到的趋势/可报名清单写成候选，已存在的不重复。
    batch_id 标记「哪一次读取」，台账默认只显示最新一批（旧的留在库里但不占界面）。"""
    batch_id = str(batch_id or now())[:40]
    added, updated = 0, 0
    for index, row in enumerate(rows or []):
        key = str(row.get("key") or "").strip()[:120]
        if not key:
            continue
        label = str(row.get("label") or key)[:160]
        item_id = str(row.get("item_id") or "")
        if item_id and not ITEM_ID.fullmatch(item_id):
            item_id = ""
        submitted = 1 if row.get("submitted") else 0
        labels = int(row.get("labels") or 0)
        # 卡片自带商品 ID 时，直接视为平台已匹配，不需要再开抽屉
        platform_items = row.get("item_ids") if isinstance(row.get("item_ids"), list) else []
        platform_items = [str(value) for value in platform_items if ITEM_ID.fullmatch(str(value))][:10]
        opportunity_id = str(row.get("opportunity_id") or "")[:32]
        existing = connection.execute(
            """SELECT submission_id, matched_items FROM submissions
            WHERE shop_id=? AND module=? AND target_key=? AND item_id=?""",
            (shop_id, module, key, item_id)).fetchone()
        detail = json.dumps({k: v for k, v in row.items()
                             if k not in ("key", "label", "item_id", "labels", "item_ids")},
                            ensure_ascii=False)[:2000]
        if existing:
            connection.execute(
                """UPDATE submissions SET labels=?, page_index=?, detail=?, updated_at=?, batch_id=?,
                opportunity_id=CASE WHEN ?='' THEN opportunity_id ELSE ? END WHERE submission_id=?""",
                (labels, index, detail, now(), batch_id, opportunity_id, opportunity_id,
                 existing["submission_id"]))
            if submitted:
                connection.execute(
                    "UPDATE submissions SET status='submitted' WHERE submission_id=?", (existing["submission_id"],))
            if platform_items:
                try:
                    previous = json.loads(existing["matched_items"] or "[]")
                except (TypeError, ValueError):
                    previous = []
                merged = previous or [{"id": value, "title": key[:60]} for value in platform_items]
                connection.execute(
                    "UPDATE submissions SET match_count=?, matched_items=? WHERE submission_id=?",
                    (len(merged), json.dumps(merged, ensure_ascii=False)[:4000], existing["submission_id"]))
            updated += 1
            continue
        matched = [{"id": value, "title": key[:60]} for value in platform_items]
        connection.execute(
            """INSERT INTO submissions (submission_id, module, shop_id, target_key, target_label, item_id,
            status, labels, page_index, match_count, matched_items, detail, opportunity_id, batch_id,
            created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid4().hex, module, shop_id, key, label, item_id,
             "submitted" if submitted else "candidate", labels, index, len(matched),
             _dump_items(matched), detail, opportunity_id, batch_id, now(), now()))
        added += 1
    return added, updated


def apply_matches(connection, shop_id, module, payload):
    """把「趋势 → 可提报商品」的匹配结果写回候选（严格/宽松模式由设置决定）。"""
    from . import rules

    mode = str(db.get_setting(connection, "opportunity_match_mode", "platform") or "platform")
    threshold = float(db.get_setting(connection, "opportunity_loose_threshold", 0.7) or 0.7)
    targets = (payload or {}).get("targets") or []
    matched_trends, total, missing = 0, 0, 0
    for entry in targets:
        key = str(entry.get("key") or "").strip()
        if not key:
            continue
        items = entry.get("items") or []
        issue = str(entry.get("issue") or "").strip()
        if mode == "platform":
            # 提报抽屉本身就是平台筛过的"该商机可提报商品"，直接用，不再按标题二次过滤
            matched = [{"id": str(item.get("id") or ""), "title": str(item.get("title") or "")[:80]}
                       for item in items
                       if item.get("id") and not item.get("disabled")]
        else:
            matched = rules.match_trend_items(key, items, "loose" if mode == "loose" else "strict", threshold)
        message = (issue or (f"平台配对 {len(matched)} 件" if matched else "页面没读到可提报商品"))
        # 只更新自己这几个字段：detail 里还有 cover/desc（商机图样、商机解读），
        # 整个覆盖会冲掉它们（2026-12-03 踩过：图像匹配拿不到商机图）
        connection.execute(
            """UPDATE submissions SET match_count=?, matched_items=?, updated_at=?,
            detail=json_set(COALESCE(NULLIF(detail,''),'{}'),
              '$.message', ?, '$.matched_at', ?, '$.page', ?, '$.via', ?, '$.quota', ?)
            WHERE shop_id=? AND module=? AND target_key=? AND item_id=''""",
            (len(matched), _dump_items(matched), now(), message, now(),
             entry.get("page") or 0, str(entry.get("via") or ""),
             str(entry.get("quota") or ""), shop_id, module, key))
        if matched:
            matched_trends += 1
            total += len(matched)
        else:
            missing += 1
    return matched_trends, total, missing


def _dump_items(items, limit=30000):
    """把商品明细序列化成**合法 JSON**：太长就丢尾部条目，绝不把 JSON 切坏。
    （之前直接切片导致 50 个商品时 JSON 变非法，读回来是空列表，提报就丢了商品 ID。）"""
    trimmed = list(items)
    while True:
        text = json.dumps(trimmed, ensure_ascii=False)
        if len(text) <= limit or len(trimmed) <= 1:
            return text[:limit]
        trimmed = trimmed[: max(1, len(trimmed) - max(1, len(trimmed) // 10))]


def apply_panel_items(connection, shop_id, module, items):
    """把「读取清单」时顺带读到的面板商品写成匹配结果（平台的配对只存在于面板里）。

    items: [{key, label, labels, page, panel_items: [{id, title, disabled}], panel_quota, panel_issue}]
    """
    matched_trends, total, missing = 0, 0, 0
    for entry in items or []:
        key = str(entry.get("key") or "").strip()
        if not key:
            continue
        rows = entry.get("panel_items")
        count = int(entry.get("panel_count") or 0)
        if not isinstance(rows, list):
            continue  # 没读面板（例如已提报的商机），保持原样
        matched = [{"id": str(row.get("id") or ""), "title": str(row.get("title") or "")[:80],
                    "reported": bool(row.get("reported")), "status": str(row.get("status") or "")[:20]}
                   for row in rows if isinstance(row, dict) and not row.get("disabled")]
        # 「可提报」只算还没提报的商品，已提报的仍留在明细里（避免重复提报）
        pending = [item for item in matched if not item.get("reported")]
        reported_count = len(matched) - len(pending)
        # 解析不到行明细时，用平台自己给的「您已选择 N 条数据」当数量，保证台账里有「能报多少件」
        total_count = len(pending) or (count if not matched else 0)
        note_text = (("可提报 %d 件（已提报 %d 件）" % (len(pending), reported_count)) if matched else
                     (("面板显示已选 %d 条（未解析到商品标题，提报时按面板默认勾选）" % count) if count
                      else str(entry.get("panel_issue") or "面板里没有可提报商品")))
        if not total_count and entry.get("panel_issue"):
            note_text += "；" + str(entry.get("panel_issue"))[:80]
        # 只更新自己这几个字段：detail 里还有 cover/desc（商机图样、商机解读）等，
        # 整个覆盖会把它们冲掉（2026-12-03 踩过：图像匹配拿不到商机图）
        cursor = connection.execute(
            """UPDATE submissions SET match_count=?, matched_items=?, updated_at=?,
            detail=json_set(COALESCE(NULLIF(detail,''),'{}'),
              '$.message', ?, '$.matched_at', ?, '$.page', ?, '$.quota', ?, '$.source', 'panel')
            WHERE shop_id=? AND module=? AND target_key=? AND item_id=''""",
            (total_count, _dump_items(matched), now(), note_text, now(),
             entry.get("page") or 0, str(entry.get("panel_quota") or ""),
             shop_id, module, key))
        if not cursor.rowcount:
            continue
        if total_count:
            matched_trends += 1
            total += total_count
        else:
            missing += 1
    return matched_trends, total, missing


def eligible_for_submit(connection, shop_id, module, *, limit, per_trend, keys=None):
    """按「标签数降序 + 每趋势轮转」挑出这一批要提报的（趋势, 商品）组合。"""
    from . import rules

    rows = candidates(connection, shop_id, module, status="candidate", limit=500)
    if keys:
        wanted = set(keys)
        rows = [row for row in rows if row["target_key"] in wanted]
    pool = []
    for row in rows:
        try:
            matched = json.loads(row.get("matched_items") or "[]")
        except (TypeError, ValueError):
            matched = []
        if not matched:
            continue
        pool.append({
            "key": row["target_key"], "label": row["target_label"], "labels": row["labels"],
            "index": row["page_index"], "matched": matched, "submission_id": row["submission_id"],
        })
    return rules.pick_precise(pool, limit=limit, per_trend=per_trend)


def candidates(connection, shop_id, module, *, status=None, limit=200, latest_batch_only=True):
    where = ["s.shop_id=?", "s.module=?"]
    params = [shop_id, module]
    if status and status != "all":
        where.append("s.status=?")
        params.append(status)
    if latest_batch_only:
        # 只显示最近一次「读取清单」读到的那批商机（历史批次留在库里，不再占界面）。
        # 用「最近被写过的那个 batch_id」判定，不依赖 batch_id 的字面排序。
        where.append("s.batch_id=(SELECT x.batch_id FROM submissions x WHERE x.shop_id=? AND x.module=?"
                     " ORDER BY x.updated_at DESC LIMIT 1)")
        params.extend([shop_id, module])
    statement = f"""SELECT s.*,
        (SELECT COUNT(*) FROM rpa_queue q
          WHERE q.status='queued' AND json_extract(q.payload,'$.submission_id')=s.submission_id) AS queue_queued,
        (SELECT COUNT(*) FROM rpa_queue q
          WHERE q.status='claimed' AND json_extract(q.payload,'$.submission_id')=s.submission_id) AS queue_claimed,
        (SELECT q.claimed_at FROM rpa_queue q
          WHERE json_extract(q.payload,'$.submission_id')=s.submission_id ORDER BY q.updated_at DESC LIMIT 1) AS last_claim,
        (SELECT q.created_at FROM rpa_queue q
          WHERE json_extract(q.payload,'$.submission_id')=s.submission_id ORDER BY q.created_at DESC LIMIT 1) AS last_enqueue
        FROM submissions s WHERE {' AND '.join(where)}
        ORDER BY CASE s.status WHEN 'queued' THEN 0 WHEN 'submitting' THEN 1 WHEN 'needs_review' THEN 2
        WHEN 'failed' THEN 3 WHEN 'candidate' THEN 4 ELSE 5 END,
        CASE WHEN s.page_index IS NULL THEN 1 ELSE 0 END, s.page_index ASC, s.updated_at DESC LIMIT ?"""
    params.append(limit)
    result = []
    for row in connection.execute(statement, params):
        record = dict(row)
        try:
            detail = json.loads(record.get("detail") or "{}")
        except (TypeError, ValueError):
            detail = {}
        record["note"] = str(detail.get("message") or detail.get("previous", {}).get("message") or "")[:160]
        record["status_label"] = STATUS_LABEL.get(record["status"], record["status"])
        record["queue_state"] = ("执行中" if record.get("queue_claimed") else
                                 "排队等待扩展" if record.get("queue_queued") else "")
        result.append(record)
    return result


def cancel_queued(connection, submission_id):
    """取消排队：删掉还没被领取的队列项，把候选退回可提报状态。"""
    row = connection.execute("SELECT * FROM submissions WHERE submission_id=?", (submission_id,)).fetchone()
    if row is None:
        return False, "记录不存在"
    if row["status"] not in ("queued", "needs_review", "failed"):
        return False, "只有排队中/需核对/失败的记录可以取消"
    removed = connection.execute(
        "DELETE FROM rpa_queue WHERE status='queued' AND json_extract(payload,'$.submission_id')=?",
        (submission_id,)).rowcount
    if connection.execute(
            "SELECT 1 FROM rpa_queue WHERE status='claimed' AND json_extract(payload,'$.submission_id')=?",
            (submission_id,)).fetchone():
        return False, "扩展正在执行这条，无法取消"
    connection.execute("UPDATE submissions SET status='candidate', updated_at=? WHERE submission_id=?",
                       (now(), submission_id))
    db.log(connection, row["shop_id"], "rpa", f"取消排队 · {row['target_label'][:30]}", "已取消",
           detail=f"移除队列项 {removed} 条")
    return True, "已取消排队"


def retry_one(connection, submission_id):
    """重新排队：把「需人工核对/失败」的记录退回候选，并立刻生成一条队列任务。"""
    row = connection.execute("SELECT * FROM submissions WHERE submission_id=?", (submission_id,)).fetchone()
    if row is None:
        return False, "记录不存在"
    if row["status"] == "queued":
        return False, "这条已经在队列里了，可在下方队列列表确认"
    module = row["module"]
    product_id = row["item_id"]
    if not product_id:
        try:
            matched = json.loads(row["matched_items"] or "[]")
        except (TypeError, ValueError):
            matched = []
        product_id = matched[0]["id"] if matched else ""
    if module == "opportunity" and not product_id:
        return False, "该趋势还没有匹配到商品，先点「分析匹配」"
    available, state = __import__("contentops.channels", fromlist=["available"]).available(
        connection, row["shop_id"], "rpa")
    if not available:
        return False, f"RPA 通道不可用（{state}）"
    connection.execute(
        "UPDATE submissions SET status='candidate', updated_at=? WHERE submission_id=?", (now(), submission_id))
    if module == "opportunity":
        # 与批量提报同一口径：一条任务 = 一个商机，带上台账里读到的商品标题
        try:
            matched = json.loads(row["matched_items"] or "[]")
        except (TypeError, ValueError):
            matched = []
        per_trend = int(db.get_setting(connection, "opportunity_per_trend", 5) or 5)
        payload = {
            "submission_id": submission_id,
            "module": module,
            "target_key": row["target_key"],
            "target_label": row["target_label"],
            "product_titles": [item.get("title") or "" for item in matched][:per_trend],
            "limit": per_trend,
        }
        action = "opportunity_submit"
    else:
        # 新品走平台自带的「批量报名」通道（单条也用批量接口，避免逐条「去报名」弹窗抓不到）
        payload = {
            "module": module,
            "submission_ids": [submission_id],
            "item_ids": [product_id] if product_id else [],
            "target_key": "批量报名",
            "target_label": row["target_label"][:60],
        }
        action = "newproduct_bulk_enroll"
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, ?, ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, row["shop_id"], action, json.dumps(payload, ensure_ascii=False), now(), now()))
    connection.execute("UPDATE submissions SET status='queued', detail=?, updated_at=? WHERE submission_id=?",
                       (json.dumps({"message": "已重新排队，等待扩展领取"}, ensure_ascii=False), now(), submission_id))
    db.log(connection, row["shop_id"], "rpa", f"重新排队 · {row['target_label'][:30]}", "排队",
           detail=f"{action} · 商品 {product_id or '—'}")
    return True, "已重新排队，等待扩展领取"


def queue_view(connection, shop_id, module=None, limit=30):
    """队列可视化：让运营看得到"还有哪些任务在等扩展"。"""
    action_map = {
        "opportunity_submit": "商机提报",
        "newproduct_enroll": "新品报名",
        "opportunity_analyze": "匹配商品",
        "opportunity_discover": "读取商机清单",
        "newproduct_discover": "读取新品清单",
        "probe_module": "页面探测",
        "publish_submit": "发布",
    }
    rows = connection.execute(
        """SELECT rpa_id, task_id, shop_id, action, status, payload, claimed_by, claimed_at, created_at
        FROM rpa_queue WHERE status IN ('queued','claimed') ORDER BY created_at LIMIT ?""", (limit,)).fetchall()
    result = []
    for row in rows:
        record = dict(row)
        try:
            payload = json.loads(record.get("payload") or "{}")
        except (TypeError, ValueError):
            payload = {}
        record["action_label"] = action_map.get(record["action"], record["action"])
        record["target"] = payload.get("target_label") or payload.get("product_id") or payload.get("module") or ""
        record["payload"] = payload
        if module and payload.get("module") and payload.get("module") != module and not record["action"].startswith(module):
            continue
        result.append(record)
    return result


def recent_logs(connection, shop_id, module, limit=40):
    label = const.MODULE_LABEL.get(module, module)
    return [dict(row) for row in connection.execute(
        """SELECT channel, action, status, error_type, detail, created_at FROM execution_logs
        WHERE shop_id=? AND (action LIKE ? OR action LIKE '%提报%' OR action LIKE '%报名%'
             OR action LIKE '%清单%' OR action LIKE '%匹配%')
        ORDER BY created_at DESC LIMIT ?""", (shop_id, f"%{label}%", limit))]


def quota(connection, shop_id, module):
    """商机发现每天 200 个（平台侧），新品按 30 天窗口不限次。
    统计口径用 submitted_at（真正提交时间），不能用 created_at（那是首次匹配时间）。"""
    if module != "opportunity":
        return {"limit": None, "used": 0, "left": None}
    limit = int(db.get_setting(connection, "opportunity_daily_quota", 200))
    used = connection.execute(
        """SELECT COUNT(*) FROM submissions WHERE shop_id=? AND module='opportunity'
        AND submitted_at>=? AND status IN ('submitting','submitted','approved','rejected')""",
        (shop_id, _day_start())).fetchone()[0]
    return {"limit": limit, "used": used, "left": max(0, limit - used)}


# ------------------------------------------------------------------ 提报动作
def record_platform_quota(connection, facts):
    """把提报回执里带的平台额度记进设置（面板副标题会显示）。"""
    quota = (facts or {}).get("quota") or {}
    if not quota.get("limit"):
        return False
    db.set_setting(connection, "platform_quota_limit", int(quota.get("limit") or 0))
    db.set_setting(connection, "platform_quota_used", int(quota.get("used") or 0))
    db.set_setting(connection, "platform_quota_remaining", int(quota.get("remaining") or 0))
    return True


def apply_platform_status(connection, shop_id, module, facts):
    """把平台的审核明细**只写进台账说明**，不改提报状态（运营要求：只看提报状态）；
    同时记录平台额度。"""
    rows = (facts or {}).get("rows") or []
    updated = 0
    for entry in rows:
        opportunity_id = str(entry.get("opportunityId") or "").strip()
        if not opportunity_id:
            continue
        counts = entry.get("counts") or {}
        joined = " · ".join(f"{name} {count} 件" for name, count in counts.items())
        reasons = [row for row in (entry.get("reasons") or []) if isinstance(row, dict)]
        rejected = [row for row in reasons if "未通过" in str(row.get("status") or "")]
        cursor = connection.execute(
            """UPDATE submissions SET detail=json_set(COALESCE(NULLIF(detail,''),'{}'),
            '$.message', ?), updated_at=? WHERE shop_id=? AND module=? AND opportunity_id=?""",
            (f"平台审核：{joined or '暂无数据'}", now(), shop_id, module, opportunity_id))
        # 未通过原因单独存一份，用来反过来调匹配词表/阈值（平台字段名各版本不一样，捞到什么存什么）
        if rejected:
            connection.execute(
                """UPDATE submissions SET detail=json_set(COALESCE(NULLIF(detail,''),'{}'),
                '$.reject_reasons', json(?)), updated_at=?
                WHERE shop_id=? AND module=? AND opportunity_id=?""",
                (json.dumps(rejected[:20], ensure_ascii=False), now(), shop_id, module,
                 opportunity_id))
        updated += cursor.rowcount
    quota = (facts or {}).get("quota") or {}
    if quota.get("limit"):
        db.set_setting(connection, "platform_quota_limit", int(quota.get("limit") or 0))
        db.set_setting(connection, "platform_quota_used", int(quota.get("used") or 0))
        db.set_setting(connection, "platform_quota_remaining", int(quota.get("remaining") or 0))
    return updated


def queue_submissions(connection, shop_id, module, *, keys=None, product_ids=None, limit=20,
                      counts=None):
    """counts: {submission_id: 提报件数}，运营在界面上按商机手动指定提报数量。"""
    """把选中的候选排进 RPA 队列，返回 (queued, skipped, message)。

    商机发现走「趋势 × 商品」精确匹配：只有匹配到商品且未提报的趋势才会排队，
    每轮按标签数降序轮转，受「每天上限 / 每趋势上限 / 平台额度」三重约束。
    """
    shop_guard = connection.execute("SELECT suspended FROM shop_guard WHERE shop_id=?", (shop_id,)).fetchone()
    if shop_guard and shop_guard["suspended"]:
        return [], [], "店铺已挂起，先解除挂起再提报"
    from . import channels

    available, state = channels.available(connection, shop_id, "rpa")
    if not available:
        return [], [], f"RPA 通道不可用（{state}）——请确认扩展已连接且通道未熔断"
    room = quota(connection, shop_id, module)
    if room["left"] is not None and room["left"] <= 0:
        return [], [], f"今日额度已用完（{room['used']}/{room['limit']}），已转待下轮提报"

    per_trend = int(db.get_setting(connection, "opportunity_per_trend", 10) or 10)
    daily_max = int(db.get_setting(connection, "opportunity_daily_max", 150) or 150)
    if module == "opportunity":
        # 一个商机 = 一条队列任务；平台单次 item.report 最多 50 件，由扩展调用时自动拆批
        cap = min(limit, daily_max, room["left"] if room["left"] is not None else limit)
        # 已提报的商机也可能还有剩余商品没报，所以只排除「排队中/执行中」
        rows = candidates(connection, shop_id, module, status="all", limit=500)
        rows = [row for row in rows if row["status"] not in ("queued", "submitting")]
        if keys:
            wanted = {str(key) for key in keys}
            rows = [row for row in rows if row["target_key"] in wanted]
        pool = []
        skipped = []
        for row in rows:
            try:
                matched = json.loads(row.get("matched_items") or "[]")
            except (TypeError, ValueError):
                matched = []
            # 有行明细，或者平台面板给了数量（match_count），都可以提报
            if not matched and not int(row["match_count"] or 0):
                continue
            item_ids = [str(item.get("id") or "") for item in matched if str(item.get("id") or "")]
            # 有商机 ID 却拿不到商品 ID（历史截断数据）：不退回页面点击，直接提示重读清单
            if str(row["opportunity_id"] or "") and not item_ids:
                skipped.append(row["target_key"] + "（商品明细缺失，请点「接口读取清单」重读）")
                continue
            api_ready = bool(str(row["opportunity_id"] or "")) and bool(item_ids)
            pool.append((row, matched, api_ready))
        # 能走接口的（有商机 ID + 商品 ID）优先，其次才是页面通道；同档里按权益标签数、页面顺序
        pool.sort(key=lambda entry: (0 if entry[2] else 1,
                                     -(int(entry[0]["labels"] or 0)),
                                     int(entry[0]["page_index"] or 0)))
        queued = []
        # 跨商机重复断言：不同品类的商机候选几乎完全相同 → 判定为平台的"兜底热门列表"
        from . import opp_gate as gate_module
        gate_switch = str(db.get_setting(connection, "opportunity_match_gate", "1")
                          or "1").strip() not in ("0", "false", "off")
        dup_keys = set()
        if gate_switch:
            item_sets, name_map = {}, {}
            for entry, matched_rows, _api_ready in pool:
                one_key = entry["target_key"]
                name_map[one_key] = one_key
                item_sets[one_key] = {str(item.get("id") or "") for item in matched_rows
                                      if str(item.get("id") or "")}
            for left, right, ratio, common in gate_module.cross_duplicates(item_sets, name_map):
                dup_keys.add(left)
                dup_keys.add(right)
                skipped.append(f"{left} × {right}：候选 {common} 件完全相同（{int(ratio * 100)}%），"
                               "判定为平台兜底列表")
        wanted_counts = {str(key): int(value) for key, value in (counts or {}).items()
                         if str(value).lstrip("-").isdigit()}
        for row, matched, api_ready in pool:
            if len(queued) >= cap:
                skipped.append(row["target_key"])
                continue
            manual = wanted_counts.get(str(row["submission_id"]))
            if manual is not None and manual <= 0:
                skipped.append(row["target_key"])
                continue
            # 只提还没提报过的商品；已提报的在明细里带 reported 标记
            pending = [item for item in matched if not item.get("reported")]
            if matched and not pending:
                skipped.append(row["target_key"] + "（商品都已提报）")
                continue
            # ---- 提报闸门（2026-12-03 复盘后改成精简口径）--------------------------
            # 平台对「店里没有对应商品」的商机会回退成店铺热门兜底列表（桶型牛仔裤和羊毛马甲返回
            # 同一条 T 恤打头的列表）。默认 platform 模式不做过滤 → 兜底列表被全量提交。
            # 现在只做两件事：① 标题必须包含商机核心品类词（同义词组内互认）；
            #              ② 不同品类的商机候选几乎完全相同（≥90%）→ 判定兜底列表，整组跳过。
            # 关掉：设置 opportunity_match_gate=0。
            from . import opp_gate
            gate_on = gate_switch
            usable = list(pending or matched)
            gate_note = ""
            if gate_on:
                outcome = opp_gate.keep_items(
                    row["target_key"],
                    [{"id": str(item.get("id") or ""), "title": str(item.get("title") or "")}
                     for item in usable])
                if outcome["verdict"]["mode"] in ("style", "invalid"):
                    # 风格型/无效商机：不自动提报（风格型留一份待确认候选）
                    from . import opp_match
                    suggestions = (opp_match.suggest_style(row["target_key"], usable, limit=3)
                                   if outcome["verdict"]["mode"] == "style" else [])
                    if suggestions:
                        try:
                            detail_json = json.loads(row["detail"] or "{}")
                        except (TypeError, ValueError):
                            detail_json = {}
                        detail_json["style_candidates"] = [
                            {"id": item["id"], "title": str(item["title"])[:60],
                             "score": item["score"], "why": item.get("reason") or ""}
                            for item in suggestions]
                        connection.execute(
                            "UPDATE submissions SET detail=?, updated_at=? WHERE submission_id=?",
                            (json.dumps(detail_json, ensure_ascii=False)[:3000], now(),
                             row["submission_id"]))
                    skipped.append(row["target_key"] + "（"
                                   + (f"风格型商机：已给 {len(suggestions)} 个待确认候选，需人工挑"
                                      if suggestions else outcome["reason"]) + "）")
                    continue
                if not outcome["kept"]:
                    if row["target_key"] in dup_keys:
                        skipped.append(row["target_key"]
                                       + "（平台兜底列表：候选与其它商机完全相同，且没有一件标题含「"
                                       + str(outcome["verdict"]["core"]) + "」，跳过）")
                    else:
                        skipped.append(row["target_key"]
                                       + "（本店无匹配商品：候选里没有标题含「"
                                       + str(outcome["verdict"]["core"]) + "」的商品，跳过）")
                    continue
                usable = outcome["kept"]
                gate_note = outcome["reason"]
                if row["target_key"] in dup_keys:
                    gate_note += "｜注意：该商机候选与其它商机高度重复（疑似平台兜底），已只提交标题对得上的"
            # 每商机件数上限（手填优先，其次 opportunity_per_trend）
            available = len(usable)
            per_row = available if manual is None else max(1, min(available, manual))
            per_row = min(per_row, max(1, per_trend))
            titles = [item.get("title") or "" for item in usable][:per_row]
            opportunity_id = str(row["opportunity_id"] or "") if "opportunity_id" in row.keys() else ""
            item_ids = [str(item.get("id") or "") for item in usable if str(item.get("id") or "")]
            item_ids = item_ids[:per_row]
            # 有商机 ID + 商品 ID 时直接走平台接口（item.report），不点页面；否则退回页面点击
            use_api = bool(opportunity_id and item_ids)
            payload = {
                "submission_id": row["submission_id"],
                "module": module,
                "target_key": row["target_key"],
                "target_label": row["target_label"],
                "product_titles": titles,
                "limit": per_trend,
            }
            action = "opportunity_submit"
            if use_api:
                action = "opportunity_api_submit"
                payload["opportunity_id"] = opportunity_id
                payload["item_ids"] = item_ids
            connection.execute(
                """INSERT INTO rpa_queue VALUES (?, '', ?, ?, ?, 'queued', NULL, '', '{}', ?, ?)""",
                (uuid4().hex, shop_id, action, json.dumps(payload, ensure_ascii=False), now(), now()))
            try:
                detail = json.loads(row["detail"] or "{}")
            except (TypeError, ValueError):
                detail = {}
            detail["queued_item"] = "、".join(titles)[:120]
            detail["channel"] = "api" if use_api else "page"
            if gate_note:
                detail["match_gate"] = str(gate_note)[:400]
            connection.execute(
                "UPDATE submissions SET status='queued', detail=?, updated_at=? WHERE submission_id=?",
                (json.dumps(detail, ensure_ascii=False)[:3000], now(), row["submission_id"]))
            queued.append({"key": row["target_key"], "label": row["target_label"],
                           "submission_id": row["submission_id"], "titles": titles,
                           "channel": "api" if use_api else "page"})
        db.log(connection, shop_id, "rpa", f"批量{const.MODULE_LABEL.get(module, module)}", "排队",
               detail=f"排队 {len(queued)} 个商机（手填件数优先，平台单次 50 件由扩展自动拆批，"
                      f"每天≤{daily_max}，额度剩 {room['left'] if room['left'] is not None else '不限'}）")
        if not queued:
            return [], skipped, ("台账里没有可提报的商机（共 "
                                 f"{len(rows)} 条，其中 0 条有未提报商品）。先点「接口读取清单」再提报。")
        return queued, skipped, f"已排队 {len(queued)} 个商机（共 {sum(len(item.get('titles') or []) for item in queued) or ''} 件）".replace("（共  件）", "")

    rows = candidates(connection, shop_id, module, status="candidate", limit=500)
    if keys:
        wanted = {str(key) for key in keys}
        rows = [row for row in rows if row["target_key"] in wanted]
    daily_max = int(db.get_setting(connection, "newproduct_daily_max", 50) or 50)
    today_done = connection.execute(
        """SELECT COUNT(*) FROM submissions WHERE shop_id=? AND module=? AND created_at>=?
        AND status IN ('submitting','submitted','approved','rejected')""",
        (shop_id, module, _day_start())).fetchone()[0]
    room = max(0, daily_max - today_done)
    queued, skipped = [], []
    take = rows[: min(limit, room)] if room else []
    skipped = rows[len(take):]
    if take:
        # 新品用平台自带的「批量报名」：一个队列任务带上全部商品 ID，避免逐条开弹窗
        payload = {
            "module": module,
            "submission_ids": [row["submission_id"] for row in take],
            "item_ids": [row["item_id"] for row in take if row["item_id"]],
            "target_key": "批量报名",
            "target_label": f"批量报名 {len(take)} 个新品",
        }
        connection.execute(
            """INSERT INTO rpa_queue VALUES (?, '', ?, 'newproduct_bulk_enroll', ?, 'queued', NULL, '', '{}', ?, ?)""",
            (uuid4().hex, shop_id, json.dumps(payload, ensure_ascii=False), now(), now()))
        connection.executemany(
            "UPDATE submissions SET status='queued', updated_at=? WHERE submission_id=?",
            [(now(), row["submission_id"]) for row in take])
        queued = take
        db.log(connection, shop_id, "rpa", f"批量{const.MODULE_LABEL.get(module, module)}", "排队",
               detail=f"一个批量任务带 {len(take)} 个商品（今日上限 {daily_max}，已用 {today_done}）")
    message = f"已排队 {len(queued)} 条（今日上限 {daily_max}，已用 {today_done}）"
    if skipped:
        message += f"，{len(skipped)} 条顺延到明天"
    return queued, skipped, message


def mark_submitting(connection, submission_id):
    connection.execute("UPDATE submissions SET status='submitting', updated_at=? WHERE submission_id=?",
                       (now(), submission_id))


def finish_submission(connection, payload, result):
    """扩展回传后写台账。提交成功不自动改审核状态，审核结果靠回查。"""
    submission_id = (payload or {}).get("submission_id") or ""
    row = connection.execute("SELECT * FROM submissions WHERE submission_id=?", (submission_id,)).fetchone()
    if row is None:
        return False, "找不到该提报记录"
    state = str((result or {}).get("state") or "failed")
    message = str((result or {}).get("message") or "")[:400]
    error_type = str((result or {}).get("error_type") or "")
    receipt = str((result or {}).get("receipt") or "")[:160]
    mapping = {
        "submitted": "submitted",
        "needs_review": "needs_review",
        "failed": "failed",
        "challenge": "needs_review",
    }
    status = mapping.get(state, "failed")
    detail = json.dumps({**{k: v for k, v in (result or {}).items() if k != "facts"},
                         "previous": json.loads(row["detail"] or "{}")}, ensure_ascii=False)[:3000]
    # 实际提交件数：优先取扩展回执里的件数（facts.submitted / facts.count）
    facts = (result or {}).get("facts") or {}
    submitted_items = 0
    for key in ("submitted", "count", "item_count", "counts"):
        value = facts.get(key) if isinstance(facts, dict) else None
        if isinstance(value, (int, float)) and value:
            submitted_items = int(value)
            break
        if isinstance(value, str) and value.isdigit():
            submitted_items = int(value)
            break
    if status == "submitted":
        connection.execute(
            "UPDATE submissions SET status=?, receipt=COALESCE(NULLIF(?,''), receipt), detail=?,"
            " submitted_at=?, item_count=?, updated_at=? WHERE submission_id=?",
            (status, receipt, detail, now(), submitted_items, now(), submission_id))
    else:
        connection.execute(
            "UPDATE submissions SET status=?, receipt=COALESCE(NULLIF(?,''), receipt), detail=?, updated_at=? "
            "WHERE submission_id=?",
            (status, receipt, detail, now(), submission_id))
    db.log(connection, row["shop_id"], "rpa", f"提报 · {row['target_label'][:40]}", STATUS_LABEL.get(status, status),
           task_id=None, error_type=error_type, detail=message)
    if status in ("failed", "needs_review"):
        db.alert(connection, "warning", "submission_failed",
                 f"{row['target_label'][:40]} 提报未完成：{message or error_type}", shop_id=row["shop_id"])
    return True, f"{row['target_label'][:40]} → {STATUS_LABEL.get(status, status)}"


def mark_reviewed(connection, submission_id, status, note=""):
    if status not in ("submitted", "approved", "rejected", "candidate"):
        raise ValueError("审核状态无效")
    connection.execute("UPDATE submissions SET status=?, detail=?, updated_at=? WHERE submission_id=?",
                       (status, json.dumps({"review_note": note[:400]}, ensure_ascii=False), now(), submission_id))
    return True


def stats(connection, shop_id, module):
    rows = connection.execute(
        "SELECT status, COUNT(*) AS total FROM submissions WHERE shop_id=? AND module=? GROUP BY status",
        (shop_id, module)).fetchall()
    counts = {row["status"]: row["total"] for row in rows}
    # 今日已提报：按真正提交时间算（submitted_at），件数按回执里记的 item_count 累加
    today = connection.execute(
        """SELECT COUNT(*) AS rows_, COALESCE(SUM(item_count),0) AS items FROM submissions
        WHERE shop_id=? AND module=? AND submitted_at>=?
        AND status IN ('submitting','submitted','approved','rejected')""",
        (shop_id, module, _day_start())).fetchone()
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "today_submitted": today["rows_"] if today else 0,
        "today_items": today["items"] if today else 0,
        "awaiting_review": counts.get("submitted", 0),
        "quota": quota(connection, shop_id, module),
    }


def view(connection, shop_id, module):
    queue_rows = connection.execute(
        "SELECT COUNT(*) FROM rpa_queue WHERE status IN ('queued','claimed')").fetchone()[0]
    analyze = connection.execute(
        """SELECT status, created_at, updated_at, claimed_at FROM rpa_queue
        WHERE action='opportunity_analyze' ORDER BY created_at DESC LIMIT 1""").fetchone()
    discover = connection.execute(
        """SELECT status, created_at, updated_at, claimed_at, result FROM rpa_queue
        WHERE action IN ('opportunity_discover','newproduct_discover') ORDER BY created_at DESC LIMIT 1""").fetchone()
    discover_job = dict(discover) if discover else None
    discover_message = ""
    if discover_job is not None:
        raw = discover_job.pop("result", "") or ""
        try:
            discover_message = str(json.loads(raw).get("message") or "")
        except (TypeError, ValueError):
            discover_message = ""
    return {
        "module": module,
        "label": const.MODULE_LABEL.get(module, module),
        "note": const.MODULE_MODE.get(module, {}).get("note", ""),
        "stats": stats(connection, shop_id, module),
        "rows": candidates(connection, shop_id, module, limit=200),
        "statuses": [{"code": code, "label": STATUS_LABEL[code]} for code in STATUSES],
        "queue_total": queue_rows,
        "queue": queue_view(connection, shop_id, module),
        "analyze_job": dict(analyze) if analyze else None,
        "discover_job": discover_job,
        "discover_message": discover_message,
        "logs": recent_logs(connection, shop_id, module),
        "filter_defaults": {
            "keywords": db.get_setting(connection, "opportunity_discover_keywords", "") or "",
            "sort_by": db.get_setting(connection, "opportunity_discover_sort", "需求热度") or "需求热度",
            "pages": db.get_setting(connection, "opportunity_discover_pages", 2) or 2,
            "read_products": bool(int(db.get_setting(connection, "opportunity_read_products", 1) or 1)),
        },
        "platform_quota": {
            "limit": int(db.get_setting(connection, "platform_quota_limit", 0) or 0),
            "used": int(db.get_setting(connection, "platform_quota_used", 0) or 0),
            "remaining": int(db.get_setting(connection, "platform_quota_remaining", 0) or 0),
        },
        "rpa_online": None,
    }
