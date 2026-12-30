"""商机发现自动提报。

每天北京时间到点：
  1. 自动排一次接口读取（10 页 × 20 = 200 个趋势，带商品明细）；
  2. 读取任务完成后，把当前批里仍有「未报且 ≥80 分匹配商品」的商机，
     按每行「可提报」件数排进提报队列。可自动补报的范围：
       - 候选（candidate）；
       - 已提报但仍有未报商品（submitted，未报商品已被匹配层排除）；
       - 提交前就校验失败、尚未调用提报接口的（needs_review 且
         last_error.error_type=trend_binding_failed）。本次读取刚刚重建了清单，
         所以这类行可安全重试；提交后回执未确认或额度不足的行不自动重试；
  3. 全程受平台剩余额度、中台每日上限、RPA 通道与全局商品去重约束。

不自动重试 failed、receipt_unconfirmed、quota_exceeded 等可能已经提交过的行。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone

from . import const, db, submissions

CHINA_TZ = timezone(timedelta(hours=8))
DEFAULT_HOUR = 9
_NEXT_TICK = [0.0]


def ensure_tables(connection):
    connection.execute(
        """CREATE TABLE IF NOT EXISTS opportunity_auto_runs (
            shop_id TEXT, day TEXT, phase TEXT DEFAULT 'discovering',
            discover_id TEXT, batch_id TEXT, queued_rows INTEGER DEFAULT 0,
            queued_items INTEGER DEFAULT 0, message TEXT DEFAULT '',
            created_at TEXT, updated_at TEXT, PRIMARY KEY(shop_id, day)
        )""")


def policy(connection):
    try:
        hour = int(db.get_setting(connection, "opportunity_auto_hour", DEFAULT_HOUR) or DEFAULT_HOUR)
    except (TypeError, ValueError):
        hour = DEFAULT_HOUR
    hour = max(0, min(23, hour))
    auto = bool(int(db.get_setting(connection, "opportunity_auto", 0) or 0))
    return {"auto": auto, "hour": hour, "at_time": f"{hour:02d}:00"}


def due(connection, shop, now=None):
    settings = policy(connection)
    if not settings["auto"]:
        return False
    current = (now or datetime.now(CHINA_TZ)).astimezone(CHINA_TZ)
    if current.hour < settings["hour"]:
        return False
    ensure_tables(connection)
    row = connection.execute(
        "SELECT 1 FROM opportunity_auto_runs WHERE shop_id=? AND day=?",
        (shop, current.date().isoformat())).fetchone()
    return row is None


def _finish(connection, run, phase, message, *, batch_id="", queued_rows=0, queued_items=0):
    connection.execute(
        """UPDATE opportunity_auto_runs SET phase=?, batch_id=?, queued_rows=?,
           queued_items=?, message=?, updated_at=? WHERE shop_id=? AND day=?""",
        (phase, batch_id or str(run["batch_id"] or ""), int(queued_rows), int(queued_items),
         str(message or "")[:500], db.now(), run["shop_id"], run["day"]))
    status = "成功" if phase == "done" else "失败"
    db.log(connection, run["shop_id"], "rpa", "商机自动提报", status, detail=str(message or "")[:400])
    if phase == "failed":
        db.alert(connection, "error", "opportunity_auto_failed",
                 f"商机自动提报失败：{str(message or '见执行日志')[:240]}", shop_id=run["shop_id"])


def _safe_auto_counts(connection, shop):
    """本次读取后可以安全自动提报的行：每行「未报且匹配」件数。

    失败/回执未确认/额度不足的行可能已经在平台提交过，绝不由自动任务重试。
    trend_binding_failed 是在调用 item.report 之前就停下的校验失败，且现在读到的
    是刚重建的清单，所以允许自动补报。已提报行只取匹配层剩下的未报商品。
    """
    rows = submissions.candidates(connection, shop, "opportunity", status="all", limit=500)
    counts = {}
    for row in rows:
        remaining = int(row["match_count"] or 0)
        if remaining <= 0 or not row.get("opportunity_id"):
            continue
        status = str(row.get("status") or "")
        eligible = status in ("candidate", "submitted")
        if status == "needs_review":
            try:
                detail = json.loads(row.get("detail") or "{}")
            except (TypeError, ValueError):
                detail = {}
            error = detail.get("last_error") if isinstance(detail.get("last_error"), dict) else {}
            eligible = str(error.get("error_type") or "") == "trend_binding_failed"
        if eligible:
            counts[row["submission_id"]] = remaining
    return counts


def _process_shop(connection, shop, now=None):
    settings = policy(connection)
    if not settings["auto"]:
        return False
    current = (now or datetime.now(CHINA_TZ)).astimezone(CHINA_TZ)
    day = current.date().isoformat()
    ensure_tables(connection)
    run = connection.execute(
        "SELECT * FROM opportunity_auto_runs WHERE shop_id=? AND day=?", (shop, day)).fetchone()
    if run is None:
        if current.hour < settings["hour"]:
            return False
        # 用户手动读清单/自动任务还没结束时，不叠加第二次读取。
        active = connection.execute(
            "SELECT 1 FROM rpa_queue WHERE shop_id=? AND action='opportunity_api_discover'"
            " AND status IN ('queued','claimed') LIMIT 1", (shop,)).fetchone()
        if active:
            return False
        from . import engine
        discover_id = engine.enqueue_api_discover(connection, shop)
        connection.execute(
            "INSERT INTO opportunity_auto_runs (shop_id, day, phase, discover_id, created_at, updated_at)"
            " VALUES (?, ?, 'discovering', ?, ?, ?)",
            (shop, day, discover_id, db.now(), db.now()))
        db.log(connection, shop, "rpa", "商机自动提报", "读取清单排队",
               detail="每天自动读 200 个趋势；完成后自动排仍有未报匹配商品的商机"
                      "（候选、已提报剩余、提交前校验失败；提交后未确认/失败不自动重试）")
        return True
    if run["phase"] != "discovering":
        return False
    job = connection.execute(
        "SELECT status, COALESCE(result,'') AS result FROM rpa_queue WHERE rpa_id=?",
        (run["discover_id"],)).fetchone()
    if job is None:
        _finish(connection, run, "failed", "自动读取任务不存在")
        return True
    if job["status"] in ("queued", "claimed"):
        return False
    if job["status"] != "done":
        _finish(connection, run, "failed", "自动读取任务失败，详见执行日志")
        return True
    try:
        result = json.loads(job["result"] or "{}")
    except (TypeError, ValueError):
        result = {}
    if str(result.get("state") or "") != "ok":
        _finish(connection, run, "failed",
                "自动读取未成功：" + str(result.get("message") or "未知原因")[:240])
        return True
    submissions.record_platform_quota(connection, result.get("facts") or {})
    batch_id = submissions._current_batch(connection, shop, "opportunity")
    counts = _safe_auto_counts(connection, shop)
    if not counts:
        _finish(connection, run, "done",
                "读取完成，当前没有可安全自动提报的未报匹配商品"
                "（提交后回执未确认、额度不足和失败的行不自动重试）",
                batch_id=batch_id)
        return True
    daily_max = int(db.get_setting(connection, "opportunity_daily_max", 200) or 200)
    platform_limit = int(db.get_setting(connection, "platform_quota_limit", 0) or 0)
    platform_left = int(db.get_setting(connection, "platform_quota_remaining", 0) or 0)
    available = daily_max
    if platform_limit > 0:
        available = min(available, max(0, platform_left))
    if available <= 0:
        _finish(connection, run, "done", "读取完成，但平台今日剩余额度为 0，未排队提报",
                batch_id=batch_id)
        return True
    queued, skipped, message = submissions.queue_submissions(
        connection, shop, "opportunity", submission_ids=list(counts), counts=counts,
        limit=available, batch_id=batch_id)
    queued_items = sum(len(row.get("titles") or []) for row in queued)
    if queued:
        _finish(connection, run, "done", message, batch_id=batch_id,
                queued_rows=len(queued), queued_items=queued_items)
    else:
        _finish(connection, run, "failed", message, batch_id=batch_id)
    return True


def tick(now=None):
    """调度线程调用：每天到点跑一次；有读取/提报排队时按节流周期继续推进。"""
    if now is None:
        if time.monotonic() < _NEXT_TICK[0]:
            return False
        _NEXT_TICK[0] = time.monotonic() + 60
    moved = False
    with db.connect() as connection:
        if not policy(connection)["auto"]:
            return False
        ensure_tables(connection)
        shops = [row["shop_id"] for row in connection.execute(
            "SELECT shop_id FROM shops WHERE shop_id<>?", (const.DEFAULT_SHOP,))]
        for shop in shops:
            try:
                moved = _process_shop(connection, shop, now=now) or moved
            except Exception as error:  # noqa: BLE001 - 自动任务不能拖垮调度线程
                db.log(connection, shop, "rpa", "商机自动提报", "失败",
                       detail=f"{type(error).__name__}：{error}"[:300])
    return moved


def status(connection, shop):
    ensure_tables(connection)
    settings = policy(connection)
    current = datetime.now(CHINA_TZ)
    run = connection.execute(
        "SELECT * FROM opportunity_auto_runs WHERE shop_id=? AND day=?",
        (shop, current.date().isoformat())).fetchone()
    record = dict(run) if run else None
    if not settings["auto"]:
        text = "未开启"
    else:
        text = f"已开启 · 每天 {settings['at_time']}（北京时间）"
        if record:
            if record["phase"] == "discovering":
                text += " · 今日自动读取中"
            elif record["phase"] == "done":
                if record["queued_items"]:
                    text += f" · 今日已排队 {record['queued_rows']} 个商机 / {record['queued_items']} 件"
                else:
                    text += " · 今日自动完成（无可排队候选）"
            else:
                text += " · 今日自动失败（详见执行日志）"
        elif current.hour < settings["hour"]:
            text += " · 今日等待到点"
    return {**settings, "text": text, "run": record}
