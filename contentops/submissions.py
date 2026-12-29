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

from . import const, db, opp_precision, opp_visual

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
def _current_batch(connection, shop_id, module):
    # 回执、审核和取消都会动 updated_at，只有成功读取清单才能切换批次（含空清单）。
    if module == "opportunity":
        batch = db.get_setting(connection, f"opportunity_batch:{shop_id}")
        if batch is not None:
            return batch
    order = "julianday(batch_id) DESC, batch_id DESC" if module == "opportunity" else "updated_at DESC"
    row = connection.execute(
        f"SELECT batch_id FROM submissions WHERE shop_id=? AND module=? ORDER BY {order} LIMIT 1",
        (shop_id, module)).fetchone()
    return row[0] if row else ""


def upsert_candidates(connection, shop_id, module, rows, batch_id=""):
    """接口商机由店铺和商机 ID 标识，名称只用于展示和核验。"""
    batch_id = str(batch_id or now())
    if module == "opportunity":
        current = _current_batch(connection, shop_id, module)
        # engine 传入 UTC 时间和同秒内递增的队列行号。旧任务晚到时连商品明细也不能覆盖。
        if re.match(r"^\d{4}-\d\d-\d\dT", current) and batch_id < current:
            return 0, 0
        db.set_setting(connection, f"opportunity_batch:{shop_id}", batch_id)
    added, updated = 0, 0
    for index, row in enumerate(rows or []):
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        opportunity_id = str(row.get("opportunity_id") or "").strip()
        label = str(row.get("label") or key)[:160]
        item_id = str(row.get("item_id") or "")
        if module == "opportunity":
            if opportunity_id and not re.fullmatch(r"[0-9]{1,32}", opportunity_id):
                continue
            # 兼容旧库的 (shop_id,module,target_key,item_id) 唯一索引，页面行与接口行隔离。
            label = key
            key = f"opp:{opportunity_id}" if opportunity_id else f"page:{key}"
            item_id = ""
        elif not ITEM_ID.fullmatch(item_id):
            item_id = ""
        submitted = bool(row.get("submitted"))
        labels = int(row.get("labels") or 0)
        # 首次以 ID 读取时沿用同一商机的历史台账，不继承同名商机的状态或商品。
        if module == "opportunity" and opportunity_id:
            existing = connection.execute(
                """SELECT submission_id, detail FROM submissions
                WHERE shop_id=? AND module=? AND opportunity_id=? AND item_id=''
                ORDER BY target_key=? DESC, updated_at DESC LIMIT 1""",
                (shop_id, module, opportunity_id, key)).fetchone()
        else:
            existing = connection.execute(
                """SELECT submission_id FROM submissions
                WHERE shop_id=? AND module=? AND target_key=? AND item_id=?""",
                (shop_id, module, key, item_id)).fetchone()
        # 面板商品单独存 matched_items。不要截断 JSON，也不要用趋势名伪造商品标题。
        detail_data = {k: v for k, v in row.items()
                       if k not in ("key", "label", "item_id", "labels", "item_ids", "panel_items")}
        if existing and module == "opportunity":
            # 2026-12-29：失败原因要跨「重新读取清单」保留。趋势字段会重建 detail，
            # 不合并的话说明栏会只剩匹配统计，看不到上次为什么失败。
            try:
                old_detail = json.loads(existing["detail"] or "{}")
            except (TypeError, ValueError):
                old_detail = {}
            if isinstance(old_detail, dict) and isinstance(old_detail.get("last_error"), dict):
                detail_data["last_error"] = old_detail["last_error"]
        detail = json.dumps(detail_data, ensure_ascii=False)
        if existing:
            connection.execute(
                """UPDATE submissions SET target_key=?, target_label=?, labels=?, page_index=?, detail=?,
                updated_at=?, batch_id=?, match_count=0, matched_items='[]',
                status=CASE WHEN ? AND status NOT IN ('queued','submitting') THEN 'submitted' ELSE status END
                WHERE submission_id=?""",
                (key, label, labels, index, detail, now(), batch_id, submitted, existing["submission_id"]))
            updated += 1
            continue
        connection.execute(
            """INSERT INTO submissions (submission_id, module, shop_id, target_key, target_label, item_id,
            status, labels, page_index, detail, opportunity_id, batch_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (uuid4().hex, module, shop_id, key, label, item_id,
             "submitted" if submitted else "candidate", labels, index,
             detail, opportunity_id, batch_id, now(), now()))
        added += 1
    return added, updated


def _verified_items(items, opportunity_id):
    """只采信逐条回显商机 ID 的商品。重复 ID 若标题或状态冲突，整件剔除。"""
    unique = {}
    blocked = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        product_id = str(item.get("id") or "").strip()
        if not ITEM_ID.fullmatch(product_id):
            continue
        title = str(item.get("title") or "").strip()
        if (not title or item.get("disabled") or not opportunity_id
                or str(item.get("opportunity_id") or "") != opportunity_id):
            blocked.add(product_id)
            continue
        value = {"id": product_id, "title": title, "opportunity_id": opportunity_id,
                 "reported": bool(item.get("reported")), "status": str(item.get("status") or "")[:20]}
        if product_id in unique and unique[product_id] != value:
            blocked.add(product_id)
        unique[product_id] = value
    return [value for key, value in unique.items() if key not in blocked]


def _rank(key, pending, visuals):
    matches = []
    for item in pending:
        visual = visuals.get(item["id"])
        verdict = opp_precision.evaluate(key, item["title"], visual)
        if verdict["ok"]:
            matches.append({**item, **verdict, "image_used": bool(visual)})
    return sorted(matches, key=lambda item: -item["score"])


def apply_matches(connection, shop_id, module, payload, *, batch_id=None, visuals=None):
    """补读与清单走相同校验。按名字返回的旧扩展结果不能覆盖已有接口配对。"""
    targets = (payload or {}).get("targets") or []
    return apply_panel_items(connection, shop_id, module, [
        {**entry, "panel_items": entry.get("items") or [], "panel_issue": entry.get("issue"),
         "panel_quota": entry.get("quota")} for entry in targets
    ], batch_id=batch_id, visuals=visuals)


def apply_panel_items(connection, shop_id, module, items, *, batch_id=None, visuals=None):
    """同批次、同商机、同趋势才可回填，平台已报商品保留在明细中。"""
    from . import rules

    if module != "opportunity":
        return 0, 0, 0
    current = _current_batch(connection, shop_id, module)
    if batch_id is not None and current != batch_id:
        return 0, 0, 0
    if visuals is None:
        visuals = opp_visual.collect(shop_id, items or [])
    mode = str(db.get_setting(connection, "opportunity_match_mode", "platform"))
    threshold = float(db.get_setting(connection, "opportunity_loose_threshold", 0.7) or 0.7)
    matched_trends, total, missing = 0, 0, 0
    for entry in items or []:
        key = str(entry.get("key") or "").strip()
        oid = str(entry.get("opportunity_id") or "").strip()
        rows = entry.get("panel_items")
        if not key or not oid or not isinstance(rows, list):
            continue
        if str(entry.get("panel_opportunity_id") or "") != oid:
            missing += 1
            continue
        matched = _verified_items(rows, oid)
        if mode in ("strict", "loose"):
            allowed = {item["id"] for item in rules.match_trend_items(key, matched, mode, threshold)}
            matched = [item for item in matched if item["reported"] or item["id"] in allowed]
        pending = [item for item in matched if not item["reported"]]
        usable = _rank(key, pending, visuals)
        count = len(usable)
        message = (f"匹配 {count} 件，已提报 {len(matched) - len(pending)} 件，"
                   f"特征不符或证据不足 {len(pending) - count} 件" if matched else
                   str(entry.get("panel_issue") or "未读到可核对商机 ID 和标题的商品"))
        cursor = connection.execute(
            """UPDATE submissions SET match_count=?, matched_items=?, updated_at=?,
            detail=json_set(CASE WHEN json_valid(detail) THEN detail ELSE '{}' END,
              '$.message', ?, '$.matched_at', ?, '$.page', ?, '$.quota', ?, '$.source', 'panel')
            WHERE shop_id=? AND module=? AND target_key=? AND target_label=? AND item_id=''
              AND opportunity_id=? AND batch_id=?""",
            (count, json.dumps(matched, ensure_ascii=False), now(), message[:400], now(),
             entry.get("page") or 0, str(entry.get("panel_quota") or ""),
             shop_id, module, f"opp:{oid}", key, oid, current))
        if cursor.rowcount and count:
            matched_trends += 1
            total += count
        else:
            missing += 1
    return matched_trends, total, missing


def _pending_items(row, visuals):
    try:
        items = json.loads(row["matched_items"] or "[]")
    except (TypeError, ValueError):
        return []
    verified = _verified_items(items, row["opportunity_id"])
    return _rank(row["target_key"], [item for item in verified if not item["reported"]], visuals)


def allocate(rows, *, limit, per_trend, counts=None, exclude=()):
    """预览和提交共用同一分配。每轮每趋势一件，高分优先，同分按标签和平台顺序。"""
    from . import rules

    blocked = set(exclude)
    pool = []
    for row in rows:
        sid = row["submission_id"]
        if row["status"] in ("queued", "submitting") or row["queue_queued"] or row["queue_claimed"]:
            continue
        count = (counts or {}).get(sid, per_trend)
        # 2026-12-29：页面「本次提报」现在默认填满可提报件数，逐行手填的数量必须被尊重；
        # per_trend 只作为未显式传 counts 时的默认值，不再把已填的数量截成 3 件。
        try:
            cap = int(count)
        except (TypeError, ValueError):
            cap = 0
        if cap > 0:
            pool.append({"key": sid, "label": row["target_label"], "labels": row["labels"],
                         "index": row["page_index"], "cap": cap,
                         "matched": [i for i in row["matches"] if i["id"] not in blocked]})
    rounds = max((item["cap"] for item in pool), default=per_trend)
    picked = rules.pick_precise(pool, limit=limit, per_trend=rounds)
    return [{**item, "submission_id": item["key"], "key": item["label"]} for item in picked]


def eligible_for_submit(connection, shop_id, module, *, limit, per_trend, keys=None):
    rows = candidates(connection, shop_id, module, status="candidate", limit=500)
    if keys is not None:
        rows = [row for row in rows if row["target_key"] in keys]
    return allocate(rows, limit=limit, per_trend=per_trend)


def candidates(connection, shop_id, module, *, status=None, limit=200, latest_batch_only=True, visuals=None):
    where = ["s.shop_id=?", "s.module=?"]
    params = [shop_id, module]
    if status and status != "all":
        where.append("s.status=?")
        params.append(status)
    if latest_batch_only:
        where.append("s.batch_id=?")
        params.append(_current_batch(connection, shop_id, module))
    by_submission = ("json_valid(q.payload) AND json_extract(q.payload,'$.submission_id') IS NOT NULL "
                     "AND json_extract(q.payload,'$.submission_id')=s.submission_id")
    statement = f"""SELECT s.*,
        (SELECT COUNT(*) FROM rpa_queue q WHERE {by_submission} AND q.status='queued') AS queue_queued,
        (SELECT COUNT(*) FROM rpa_queue q WHERE {by_submission} AND q.status='claimed') AS queue_claimed,
        (SELECT q.claimed_at FROM rpa_queue q WHERE {by_submission} ORDER BY q.updated_at DESC LIMIT 1) AS last_claim,
        (SELECT q.created_at FROM rpa_queue q WHERE {by_submission} ORDER BY q.updated_at DESC LIMIT 1) AS last_enqueue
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
        if module == "opportunity":
            # 不让数据库内部的唯一键进入匹配词和平台请求。历史未核验明细须重读。
            if record["target_key"] == f"opp:{record['opportunity_id']}":
                record["target_key"] = record["target_label"]
            else:
                record["target_key"] = record["target_label"] or record["target_key"]
                record["match_count"] = 0
                record["matched_items"] = "[]"
                detail["message"] = "缺少已核验的商机和商品 ID，请重新接口读取清单"
        last_error = detail.get("last_error") if isinstance(detail.get("last_error"), dict) else {}
        if record["status"] in ("failed", "needs_review") and last_error.get("message"):
            # 失败/待核对行优先显示最近一次失败原因；重新读取清单后的匹配统计不再盖住它。
            record["note"] = str(last_error.get("message"))[:160]
        else:
            record["note"] = str(detail.get("message") or detail.get("previous", {}).get("message") or "")[:160]
        record["status_label"] = STATUS_LABEL.get(record["status"], record["status"])
        record["queue_state"] = ("执行中" if record.get("queue_claimed") else
                                 "排队等待扩展" if record.get("queue_queued") else "")
        result.append(record)
    if module == "opportunity":
        if visuals is None:
            visuals = opp_visual.collect(shop_id, [{"items": json.loads(row["matched_items"])}
                                                    for row in result if row["matched_items"]])
        for row in result:
            row["matches"] = _pending_items(row, visuals)
            row["match_count"] = len(row["matches"])
            if row["matched_items"] != "[]" and row["status"] == "candidate":
                row["note"] = (row["matches"][0]["reason"] if row["matches"] else
                               "无符合特征的未报商品")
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
    if module == "opportunity":
        if row["status"] not in ("failed", "needs_review"):
            return False, "只能重试失败或需人工核对的商机"
        queued, skipped, message = queue_submissions(
            connection, row["shop_id"], module, submission_ids=[submission_id], batch_id=row["batch_id"], limit=1)
        return bool(queued), (skipped[0] if skipped else message)
    product_id = row["item_id"]
    if not product_id:
        try:
            matched = json.loads(row["matched_items"] or "[]")
        except (TypeError, ValueError):
            matched = []
        product_id = matched[0]["id"] if matched else ""
    available, state = __import__("contentops.channels", fromlist=["available"]).available(
        connection, row["shop_id"], "rpa")
    if not available:
        return False, f"RPA 通道不可用（{state}）"
    connection.execute(
        "UPDATE submissions SET status='candidate', updated_at=? WHERE submission_id=?", (now(), submission_id))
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
        "opportunity_api_submit": "商机提报",
        "opportunity_api_discover": "读取商机清单",
        "newproduct_enroll": "新品报名",
        "opportunity_analyze": "匹配商品",
        "opportunity_discover": "读取商机清单",
        "newproduct_discover": "读取新品清单",
        "probe_module": "页面探测",
        "publish_submit": "发布",
    }
    rows = connection.execute(
        """SELECT rpa_id, task_id, shop_id, action, status, payload, claimed_by, claimed_at, created_at
        FROM rpa_queue WHERE shop_id=? AND status IN ('queued','claimed')
        ORDER BY created_at LIMIT ?""", (shop_id, limit)).fetchall()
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
            """UPDATE submissions SET detail=json_set(CASE WHEN json_valid(detail) THEN detail ELSE '{}' END,
            '$.message', ?), updated_at=? WHERE shop_id=? AND module=? AND opportunity_id=?""",
            (f"平台审核：{joined or '暂无数据'}", now(), shop_id, module, opportunity_id))
        # 未通过原因单独存一份，用来反过来调匹配词表/阈值（平台字段名各版本不一样，捞到什么存什么）
        if rejected:
            connection.execute(
                """UPDATE submissions SET detail=json_set(CASE WHEN json_valid(detail) THEN detail ELSE '{}' END,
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
                      counts=None, submission_ids=None, batch_id=None):
    """按本批选中的台账记录排队，counts 按 submission_id 指定每个商机的提报件数。"""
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
        cap = min(limit, daily_max, room["left"])
        if batch_id is not None and batch_id != _current_batch(connection, shop_id, module):
            return [], ["批次已更新"], "商机清单已更新，请重新选择要提报的商机"
        rows = candidates(connection, shop_id, module, status="all", limit=500)
        if submission_ids is not None:
            selected = set(submission_ids)
            rows = [row for row in rows if row["submission_id"] in selected]
            if not selected or len(rows) != len(selected):
                return [], ["记录已失效"], "选中的商机不在本批清单中，请重新选择"
        elif keys is not None:
            wanted = set(keys)
            rows = [row for row in rows if row["target_key"] in wanted]
            if not wanted or len(rows) != len(wanted) or {row["target_key"] for row in rows} != wanted:
                return [], ["名称不唯一或已失效"], "商机名称不唯一或已失效，请按本批记录重新选择"
        wanted_counts = {str(key): int(value) for key, value in (counts or {}).items()
                         if str(value).lstrip("-").isdigit()}
        # 2026-12-28：改用 opp_precision 的逐条打分（品类/属性/风格证据 ≥80）后，
        # 由 rules.pick_precise 按「每轮每商机一件、分数优先、同商品不重复占多个商机」分配。
        picked = allocate(rows, limit=cap, per_trend=per_trend, counts=wanted_counts)
        by_sid = {}
        for entry in picked:
            by_sid.setdefault(entry["submission_id"], []).append(entry)
        row_by_id = {row["submission_id"]: row for row in rows}
        queued, skipped = [], []
        for sid, chosen in by_sid.items():
            row = row_by_id[sid]
            key = row["target_key"]
            titles = [item["item_title"] for item in chosen]
            ids = [item["item_id"] for item in chosen]
            payload = {
                "submission_id": sid, "batch_id": row["batch_id"], "module": module,
                "target_key": key, "target_label": row["target_label"],
                "opportunity_id": row["opportunity_id"],
                "item_ids": ids, "product_titles": titles,
                "limit": len(ids), "daily_max": daily_max,
            }
            # 选中后若清单被刷新或另一请求抢先排队，拒绝派发过期配对。
            updated = connection.execute(
                """UPDATE submissions SET status='queued', updated_at=?,
                detail=json_set(CASE WHEN json_valid(detail) THEN detail ELSE '{}' END,
                                '$.queued_item', ?, '$.channel', 'api')
                WHERE submission_id=? AND batch_id=? AND matched_items=?
                  AND status NOT IN ('queued','submitting')
                  AND batch_id=(SELECT json_extract(value,'$') FROM settings WHERE key=?)""",
                (now(), "、".join(titles)[:120], sid, row["batch_id"], row["matched_items"],
                 f"opportunity_batch:{shop_id}"))
            if not updated.rowcount:
                skipped.append(key + "（清单已更新）")
                continue
            connection.execute(
                """INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_submit', ?, 'queued', NULL, '', '{}', ?, ?)""",
                (uuid4().hex, shop_id, json.dumps(payload, ensure_ascii=False), now(), now()))
            queued.append({"key": key, "label": row["target_label"], "submission_id": sid,
                           "titles": titles, "channel": "api"})
        for row in rows:
            if row["submission_id"] not in by_sid and not row.get("matches"):
                skipped.append(row["target_label"] + "（无符合特征的未报商品）")
        # 给运营解释「选中/填写 N 件，实际只排队 M 件」的差额：
        # 同一商品可能同时命中多个商机，同一批只分配一次；其余差额是本次额度不够。
        requested_items, unique_items = 0, set()
        for row in rows:
            if (row["status"] in ("queued", "submitting") or row["queue_queued"]
                    or row["queue_claimed"]):
                continue
            count = wanted_counts.get(row["submission_id"], per_trend)
            try:
                row_cap = int(count)
            except (TypeError, ValueError):
                row_cap = 0
            if row_cap <= 0:
                continue
            chosen_ids = [item["id"] for item in (row.get("matches") or [])[:row_cap]]
            requested_items += len(chosen_ids)
            unique_items.update(chosen_ids)
        duplicate_items = max(0, requested_items - len(unique_items))
        limit_skipped = max(0, len(unique_items) - len(picked))
        total = sum(len(item["titles"]) for item in queued)
        message = f"已排队 {len(queued)} 个商机（共 {total} 件）" if queued else (
            skipped[0] if skipped else "没有可提报的商机，请重新接口读取清单")
        notes = []
        if queued and duplicate_items:
            notes.append(
                f"你填的 {requested_items} 件里有 {duplicate_items} 件是同一商品命中多个商机"
                "（同一批只提报一次）")
        if queued and limit_skipped:
            notes.append(f"{limit_skipped} 件因本次平台剩余额度/每日上限不够没排")
        if notes:
            message += "（" + "；".join(notes) + "，未排的仍留在列表）"
        db.log(connection, shop_id, "rpa", f"批量{const.MODULE_LABEL.get(module, module)}", "排队",
               detail=message)
        return queued, skipped, message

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
    if row["module"] == "opportunity" and status == "submitted":
        # 成功回执必须对应派发时的整组商品。平台回传失败或部分成功时不猜测已提交件数。
        ids = payload.get("item_ids")
        if not (isinstance(facts, dict) and facts.get("verified") is True
                and row["opportunity_id"] and facts.get("opportunityId") == payload.get("opportunity_id") == row["opportunity_id"]
                and facts.get("targetKey") == payload.get("target_key") == row["target_label"]
                and isinstance(ids, list) and ids and facts.get("itemIds") == ids
                and all(isinstance(value, str) and ITEM_ID.fullmatch(value) for value in ids)
                and len(set(ids)) == len(ids) and submitted_items in (0, len(ids))):
            status, error_type = "needs_review", "trend_binding_failed"
            message = "提报回执缺少核验信息，或商机、趋势和商品与派单不一致，请人工核对"
            receipt = ""
        else:
            submitted_items = len(ids)
            matched = _verified_items(json.loads(row["matched_items"] or "[]"), row["opportunity_id"])
            for item in matched:
                if item["id"] in ids:
                    item["reported"] = True
            remaining = _rank(row["target_label"], [item for item in matched if not item["reported"]],
                              opp_visual.collect(row["shop_id"], [{"items": matched}]))
            connection.execute("UPDATE submissions SET matched_items=?, match_count=? WHERE submission_id=?",
                               (json.dumps(matched, ensure_ascii=False), len(remaining), submission_id))
    try:
        previous = json.loads(row["detail"] or "{}")
    except (TypeError, ValueError):
        previous = {}
    detail_data = {**{k: v for k, v in (result or {}).items() if k != "facts"},
                   "state": status, "message": message, "error_type": error_type,
                   "previous": previous}
    if status in ("failed", "needs_review"):
        detail_data["last_error"] = {"state": status, "error_type": error_type,
                                     "message": message, "at": now()}
    else:
        detail_data.pop("last_error", None)
    detail = json.dumps(detail_data, ensure_ascii=False)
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


def today_successes(connection, shop_id, module, since):
    """商机今日成功提报：按成功任务回执统计，同一商机分多次提交只算一个商机，件数累加。

    2026-12-29：原来的「今日提报」按 submissions 当前状态 + submitted_at 统计，
    已提报的商机当天再重试失败就会从今日数里掉出去，而且同商机多次提交只算最后一次的
    item_count。这里改为数今天完成、state=submitted 且回执 verifiedItemIds 的任务：
    条数 = 去重后的商机任务数，件数 = 已核验成功的商品件数。
    """
    if module != "opportunity":
        return 0, 0
    statement = (
        "SELECT payload, result FROM rpa_queue WHERE status='done'"
        " AND action IN ('opportunity_api_submit','opportunity_submit')"
        " AND updated_at>=? AND json_valid(payload) AND json_valid(result)"
        " AND json_extract(result,'$.state')='submitted'"
        " AND json_extract(result,'$.facts.verified')=1")
    params = [since]
    if shop_id:
        statement += " AND shop_id=?"
        params.append(shop_id)
    themes, items = set(), 0
    for row in connection.execute(statement, params):
        try:
            payload = json.loads(row["payload"] or "{}")
            result = json.loads(row["result"] or "{}")
        except (TypeError, ValueError):
            continue
        submission_id = str(payload.get("submission_id") or "")
        verified = (result.get("facts") or {}).get("verifiedItemIds")
        if not submission_id or not isinstance(verified, list):
            continue
        themes.add(submission_id)
        items += len(verified)
    return len(themes), items


def stats(connection, shop_id, module):
    if module == "opportunity":
        # 2026-12-29：商机概览/面板统计跟当前批对齐，避免把历史批的旧行算进「待提报/失败」。
        batch = _current_batch(connection, shop_id, module)
        rows = connection.execute(
            "SELECT status, COUNT(*) AS total FROM submissions"
            " WHERE shop_id=? AND module=? AND batch_id=? GROUP BY status",
            (shop_id, module, batch)).fetchall()
    else:
        rows = connection.execute(
            "SELECT status, COUNT(*) AS total FROM submissions WHERE shop_id=? AND module=? GROUP BY status",
            (shop_id, module)).fetchall()
    counts = {row["status"]: row["total"] for row in rows}
    if module == "opportunity":
        today_submitted, today_items = today_successes(connection, shop_id, module, _day_start())
    else:
        today = connection.execute(
            """SELECT COUNT(*) AS rows_, COALESCE(SUM(item_count),0) AS items FROM submissions
            WHERE shop_id=? AND module=? AND submitted_at>=?
            AND status IN ('submitting','submitted','approved','rejected')""",
            (shop_id, module, _day_start())).fetchone()
        today_submitted = today["rows_"] if today else 0
        today_items = today["items"] if today else 0
    return {
        "counts": counts,
        "total": sum(counts.values()),
        "today_submitted": today_submitted,
        "today_items": today_items,
        "awaiting_review": counts.get("submitted", 0),
        "quota": quota(connection, shop_id, module),
    }


def view(connection, shop_id, module):
    queue_rows = connection.execute(
        "SELECT COUNT(*) FROM rpa_queue WHERE shop_id=? AND status IN ('queued','claimed')", (shop_id,)).fetchone()[0]
    analyze = connection.execute(
        """SELECT rpa_id, status, created_at, updated_at, claimed_at FROM rpa_queue
        WHERE shop_id=? AND action='opportunity_analyze' ORDER BY created_at DESC, rowid DESC LIMIT 1""",
        (shop_id,)).fetchone() if module == "opportunity" else None
    discover = connection.execute(
        """SELECT rpa_id, status, created_at, updated_at, claimed_at, result FROM rpa_queue
        WHERE shop_id=? AND action IN (?,?) ORDER BY created_at DESC, rowid DESC LIMIT 1""",
        (shop_id, module + "_discover",
         "opportunity_api_discover" if module == "opportunity" else "newproduct_discover")).fetchone()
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
