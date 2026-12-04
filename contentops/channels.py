"""4.6.4 / 4.7 通道状态机、切换预算、熔断与发布频控。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from . import const, db


def now_dt() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def local_day(moment=None) -> str:
    moment = moment or now_dt()
    return (moment + timedelta(hours=8)).strftime("%Y-%m-%d")


# ----------------------------------------------------------------- 状态表
def ensure(connection, shop_id, channels=None):
    for channel in channels or const.CHANNEL_CODES:
        connection.execute(
            """INSERT INTO channel_states (shop_id, channel, state, reason, updated_at)
            VALUES (?, ?, 'CLOSED', '初始状态', ?) ON CONFLICT(shop_id, channel) DO NOTHING""",
            (shop_id, channel, db.now()),
        )
    connection.execute(
        """INSERT INTO shop_guard (shop_id, suspended, reason, since, updated_at)
        VALUES (?, 0, '', '', ?) ON CONFLICT(shop_id) DO NOTHING""",
        (shop_id, db.now()),
    )


def state(connection, shop_id, channel):
    row = connection.execute(
        "SELECT * FROM channel_states WHERE shop_id=? AND channel=?", (shop_id, channel)
    ).fetchone()
    if row is None:
        ensure(connection, shop_id, (channel,))
        row = connection.execute(
            "SELECT * FROM channel_states WHERE shop_id=? AND channel=?", (shop_id, channel)
        ).fetchone()
    return dict(row)


def states(connection, shop_id):
    ensure(connection, shop_id)
    return [dict(row) for row in connection.execute(
        "SELECT * FROM channel_states WHERE shop_id=? ORDER BY channel", (shop_id,))]


def guard(connection, shop_id):
    ensure(connection, shop_id)
    return dict(connection.execute("SELECT * FROM shop_guard WHERE shop_id=?", (shop_id,)).fetchone())


def suspended(connection, shop_id) -> bool:
    return bool(guard(connection, shop_id)["suspended"])


def suspend(connection, shop_id, reason):
    connection.execute(
        """INSERT INTO shop_guard VALUES (?, 1, ?, ?, ?)
        ON CONFLICT(shop_id) DO UPDATE SET suspended=1, reason=excluded.reason,
        since=excluded.since, updated_at=excluded.updated_at""",
        (shop_id, reason, db.now(), db.now()),
    )
    connection.execute("UPDATE tasks SET status='circuit_open', terminal_reason=?, updated_at=? "
                       "WHERE shop_id=? AND status IN ('pending','fetching','generating','publishing')",
                       (reason, db.now(), shop_id))
    db.alert(connection, "critical", "shop_suspended", f"店铺 {shop_id} 双通道熔断，全部任务挂起：{reason}",
             shop_id=shop_id)


def resume(connection, shop_id, reason="人工恢复"):
    connection.execute(
        "UPDATE shop_guard SET suspended=0, reason=?, updated_at=? WHERE shop_id=?",
        (reason, db.now(), shop_id),
    )
    for channel in const.CHANNEL_CODES:
        connection.execute(
            "UPDATE channel_states SET state='CLOSED', reason=?, open_since=NULL, cooldown_until=NULL, "
            "half_open_test_task=NULL, updated_at=? WHERE shop_id=? AND channel=?",
            (reason, db.now(), shop_id, channel),
        )
    db.alert(connection, "info", "shop_resumed", f"店铺 {shop_id} 通道已人工恢复：{reason}", shop_id=shop_id)


def refresh(connection):
    """冷却期结束的 OPEN 转 HALF_OPEN；返回状态变化条数。"""
    rows = connection.execute(
        "SELECT shop_id, channel, cooldown_until FROM channel_states WHERE state='OPEN'").fetchall()
    changed = 0
    for row in rows:
        until = parse(row["cooldown_until"])
        if until and until <= now_dt():
            connection.execute(
                "UPDATE channel_states SET state='HALF_OPEN', reason='冷却期结束，允许 1 个试探任务', "
                "half_open_test_task=NULL, updated_at=? WHERE shop_id=? AND channel=?",
                (db.now(), row["shop_id"], row["channel"]))
            db.log(connection, row["shop_id"], row["channel"], "冷却期结束", "试探")
            changed += 1
    return changed


def open_channel(connection, shop_id, channel, reason, *, cooldown=None, alert=True):
    cooldown = const.DEFAULT_COOLDOWN.get(channel, 900) if cooldown is None else cooldown
    until = now_dt() + timedelta(seconds=cooldown)
    connection.execute(
        """INSERT INTO channel_states VALUES (?, ?, 'OPEN', ?, ?, ?, NULL, ?)
        ON CONFLICT(shop_id, channel) DO UPDATE SET state='OPEN', reason=excluded.reason,
        open_since=excluded.open_since, cooldown_until=excluded.cooldown_until,
        half_open_test_task=NULL, updated_at=excluded.updated_at""",
        (shop_id, channel, reason, db.now(), iso(until), db.now()),
    )
    db.log(connection, shop_id, channel, "熔断", "熔断", error_type="", detail=reason)
    if alert:
        db.alert(connection, "warning", "channel_open",
                 f"{shop_id} 的{const.CHANNEL_LABEL.get(channel, channel)}通道熔断：{reason}", shop_id=shop_id)
    # 双通道同时熔断 → 店铺挂起
    both = {row["channel"]: row["state"] for row in connection.execute(
        "SELECT channel, state FROM channel_states WHERE shop_id=?", (shop_id,))}
    if both.get("protocol") == "OPEN" and both.get("rpa") == "OPEN":
        suspend(connection, shop_id, "协议层与 RPA 通道同时熔断")


def close_channel(connection, shop_id, channel, reason="正常"):
    connection.execute(
        """INSERT INTO channel_states VALUES (?, ?, 'CLOSED', ?, NULL, NULL, NULL, ?)
        ON CONFLICT(shop_id, channel) DO UPDATE SET state='CLOSED', reason=excluded.reason,
        open_since=NULL, cooldown_until=NULL, half_open_test_task=NULL, updated_at=excluded.updated_at""",
        (shop_id, channel, reason, db.now()),
    )


def start_probe(connection, shop_id, channel, task_id=""):
    connection.execute(
        "UPDATE channel_states SET state='HALF_OPEN', half_open_test_task=?, updated_at=? "
        "WHERE shop_id=? AND channel=?",
        (task_id, db.now(), shop_id, channel),
    )


def available(connection, shop_id, channel) -> tuple:
    """能不能选这条通道：OPEN 一律禁止；HALF_OPEN 只放 1 个试探任务。"""
    if suspended(connection, shop_id):
        return False, "店铺已挂起，等待人工介入"
    record = state(connection, shop_id, channel)
    if record["state"] == "OPEN":
        until = parse(record["cooldown_until"])
        left = int((until - now_dt()).total_seconds()) if until else 0
        return False, f"通道熔断中，剩余冷却 {max(0, left)} 秒"
    if record["state"] == "HALF_OPEN" and record["half_open_test_task"]:
        return False, "试探任务占用中"
    return True, record["state"]


# ----------------------------------------------------------------- 切换预算
def switch_count_last_hour(connection, shop_id) -> int:
    row = connection.execute(
        "SELECT COUNT(*) FROM switch_log WHERE shop_id=? AND created_at>=?",
        (shop_id, iso(now_dt() - timedelta(hours=1))),
    ).fetchone()
    return int(row[0])


def can_switch(connection, task) -> tuple:
    if int(task["switch_count"] or 0) >= 1:
        return False, "任务已切换过通道，禁止 A→B→A"
    if suspended(connection, task["shop_id"]):
        return False, "店铺已挂起"
    return True, ""


def record_switch(connection, task, from_channel, to_channel, reason):
    budget = int(db.get_setting(connection, "shop_switch_budget", 10))
    used = switch_count_last_hour(connection, task["shop_id"])
    connection.execute(
        "INSERT INTO switch_log VALUES (?, ?, ?, ?, ?, ?, ?)",
        (uuid4().hex, task["shop_id"], task["id"], from_channel, to_channel, reason[:300], db.now()),
    )
    history = json.loads(task["channel_history"] or "[]")
    history.append({"from": from_channel, "to": to_channel, "reason": reason, "at": db.now()})
    connection.execute(
        "UPDATE tasks SET switch_count=switch_count+1, channel_history=?, updated_at=? WHERE id=?",
        (json.dumps(history, ensure_ascii=False), db.now(), task["id"]),
    )
    db.log(connection, task["shop_id"], to_channel, "通道切换", "切换",
           task_id=task["id"], switch_from=from_channel, switch_to=to_channel, detail=reason)
    if used + 1 > budget:
        suspend(connection, task["shop_id"], f"每小时通道切换超过 {budget} 次上限")
        return False
    return True


def pick_channel(connection, task, action="publish_submit") -> tuple:
    """按 4.6.1 分工与状态机选择执行通道；返回 (通道, 说明)。"""
    preferred, fallback = const.ACTION_ROUTING.get(action, ("rpa", "protocol"))
    candidates = [task["channel_pref"]] if task["channel_pref"] else []
    for channel in (preferred, fallback):
        if channel not in candidates and channel in ("protocol", "rpa"):
            candidates.append(channel)
    if int(task["switch_count"] or 0) >= 1 and len(candidates) > 1:
        candidates = candidates[1:]
    notes = []
    for channel in candidates:
        ok, reason = available(connection, task["shop_id"], channel)
        if ok:
            return channel, f"{const.CHANNEL_LABEL[channel]}可用"
        notes.append(f"{const.CHANNEL_LABEL[channel]}：{reason}")
    return "", "；".join(notes)


# ----------------------------------------------------------------- 发布频控
def publishes_today(connection, shop_id, product_id, position_type, day=None):
    day = day or local_day()
    rows = connection.execute(
        """SELECT created_at, status FROM publishes
        WHERE position_type=? AND status IN ('submitted','published','publishing')
          AND task_id IN (SELECT id FROM tasks WHERE product_id=? AND shop_id=?)""",
        (position_type, product_id, shop_id),
    ).fetchall()
    return sum(1 for row in rows if local_day(parse(row["created_at"])) == day)


def publish_guard(connection, task) -> tuple:
    """发布前频控校验：单品单位置 3 条预警、5 条阻断。"""
    safe = int(db.get_setting(connection, "product_daily_safe", 3))
    cap = int(db.get_setting(connection, "product_daily_cap", 5))
    used = publishes_today(connection, task["shop_id"], task["product_id"], task["position_type"])
    if used >= cap:
        return False, f"该商品在{const.POSITION_LABEL.get(task['position_type'], task['position_type'])}今日已提交 {used} 条，达到 {cap} 条硬上限"
    if used >= safe:
        return True, f"已达 {safe} 条安全线（今日 {used} 条），本条继续按硬上限放行"
    return True, f"今日同商品单位置已提交 {used} 条"


def publish_density(connection, shop_id, window_minutes=60) -> int:
    since = iso(now_dt() - timedelta(minutes=window_minutes))
    row = connection.execute(
        "SELECT COUNT(*) FROM publishes WHERE created_at>=? AND task_id IN (SELECT id FROM tasks WHERE shop_id=?)",
        (since, shop_id)).fetchone()
    return int(row[0])
