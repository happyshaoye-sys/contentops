"""中台启动引导：建表、矩阵播种、店铺与准入初始化、旧任务迁移。"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from uuid import uuid4

import jimeng
import workflow as flow

from . import channels, const, db, specs

LOGGER = logging.getLogger("contentops.bootstrap")

ADDED_COLUMNS = {
    "shops": {
        "platform_shop_id": "TEXT NOT NULL DEFAULT ''",
        "note": "TEXT NOT NULL DEFAULT ''",
    },
    "video_specs": {
        "default_ratio": "TEXT NOT NULL DEFAULT '3:4'",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    },
    "channel_states": {
        "reason": "TEXT NOT NULL DEFAULT ''",
        "open_since": "TEXT",
        "cooldown_until": "TEXT",
        "half_open_test_task": "TEXT",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
    },
    "readiness_checks": {
        "fallback_behavior": "TEXT NOT NULL DEFAULT ''",
        "blocker_reason": "TEXT NOT NULL DEFAULT ''",
        "owner": "TEXT NOT NULL DEFAULT ''",
        "planned_resolve_date": "TEXT NOT NULL DEFAULT ''",
        "checked_at": "TEXT NOT NULL DEFAULT ''",
    },
    "execution_logs": {
        "error_type": "TEXT NOT NULL DEFAULT ''",
        "retry_count": "INTEGER NOT NULL DEFAULT 0",
        "switch_from": "TEXT NOT NULL DEFAULT ''",
        "switch_to": "TEXT NOT NULL DEFAULT ''",
        "is_terminal": "INTEGER NOT NULL DEFAULT 0",
        "alert_sent": "INTEGER NOT NULL DEFAULT 0",
        "detail": "TEXT NOT NULL DEFAULT ''",
        "created_at": "TEXT NOT NULL DEFAULT ''",
    },
    "publishes": {
        "shop_id": "TEXT NOT NULL DEFAULT ''",        "asset_id": "TEXT NOT NULL DEFAULT ''",
        "attempt": "INTEGER NOT NULL DEFAULT 1",
        "error_type": "TEXT NOT NULL DEFAULT ''",
        "ai_label": "INTEGER NOT NULL DEFAULT 0",
        "caption": "TEXT NOT NULL DEFAULT ''",
        "detail": "TEXT NOT NULL DEFAULT ''",
        "published_at": "TEXT NOT NULL DEFAULT ''",
    },
    "submissions": {
        # 真正提交给平台的时间与件数：今日已提报 / 额度要按它算
        "submitted_at": "TEXT NOT NULL DEFAULT ''",
        "item_count": "INTEGER NOT NULL DEFAULT 0",
        "labels": "INTEGER NOT NULL DEFAULT 0",
        "match_count": "INTEGER NOT NULL DEFAULT 0",
        "matched_items": "TEXT NOT NULL DEFAULT '[]'",
        "page_index": "INTEGER NOT NULL DEFAULT 0",
        "receipt": "TEXT NOT NULL DEFAULT ''",
        "item_id": "TEXT NOT NULL DEFAULT ''",
        "opportunity_id": "TEXT NOT NULL DEFAULT ''",
        "batch_id": "TEXT NOT NULL DEFAULT ''",
    },
}

READINESS_TEMPLATE = {
    "soutui": {
        1: ("未验证", "商品素材走 L1–L4 降级链；需在授权店铺实测主图、详情图与商品视频读取成功率。", ""),
        2: ("未验证", "需要店铺授权与搜推素材发布权限。", ""),
        3: ("未验证", "按位置取规格、视频上传、封面选择、发布提交需实测页面路径。", ""),
        4: ("未验证", "发布状态、精选标识、曝光点击回流需可回查。", ""),
        5: ("未验证", "单品单位置 3–5 条/天；查重阈值 50%–80%。", ""),
        6: ("降级", "读取授权失效 → 该店铺读取通道置 OPEN 并暂停任务。", ""),
    },
    "content": {
        1: ("未验证", "主图素材、平台推荐标签、商品关联候选需实测读取。", ""),
        2: ("未验证", "内容中心/光合平台发布权限与标签读取权限需申请。", ""),
        3: ("未验证", "视频上传、标题填写、标签选择、商品关联、发布提交待验证。", ""),
        4: ("未验证", "审核状态、播放数据、商品引流数据回查通道待确认。", ""),
        5: ("未验证", "标题 ≤15 字；关联 1–6 个；按位置套用 4.9 规格。", ""),
        6: ("降级", "标签获取失败 → 降级人工填写提醒；商品关联失败 → 安全停止。", ""),
    },
    "follow": {
        1: ("未验证", "买家分群、历史触达记录、商品上新数据需实测。", ""),
        2: ("未验证", "订阅消息与专属客服原生通道授权待确认。", ""),
        3: ("未验证", "文案生成、触达编排、原生通道发送待验证。", ""),
        4: ("未验证", "打开率、进店率、转化数据回查待确认。", ""),
        5: ("未验证", "买家 7 天冷却；单日单店 2 条；跨店 5–10 条。", ""),
        6: ("降级", "触达窗口耗尽 → 顺延至下一窗口；频控不通过 → 阻断并告警。", ""),
    },
    "opportunity": {
        1: ("未验证", "近 7 天成交上升前 20 的趋势标签读取稳定性待测（页面 AB 实验影响）。", ""),
        2: ("未验证", "商机提报权限待申请。", ""),
        3: ("未验证", "商品-趋势匹配校验与提报动作待验证。", ""),
        4: ("未验证", "审核状态 2–7 天回查口径待确认（是否返回驳回原因）。", ""),
        5: ("未验证", "每天 200 个额度，店铺维度或账号维度待确认。", ""),
        6: ("降级", "额度耗尽 → 转待下轮队列；连续驳回 → 暂停该趋势标签提报。", ""),
    },
    "newproduct": {
        1: ("未验证", "待孵化可报名新品清单查询稳定性待测。", ""),
        2: ("未验证", "新品孵化报名权限待申请。", ""),
        3: ("未验证", "条件校验与报名提报待验证。", ""),
        4: ("未验证", "报名审核结果回查通道待确认。", ""),
        5: ("未验证", "30 天窗口；类目主图视频要求。", ""),
        6: ("降级", "超 30 天 → 移出队列；查询失败 → 暂停当日提报。", ""),
    },
}


def _add_missing_columns(connection, table, definitions):
    existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
    if not existing:
        return
    for column, definition in definitions.items():
        if column not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_flywheel_day_seq(connection):
    """flywheel_days 的主键从 (店铺, 业务日) 改成 (店铺, 业务日, 第几批)。

    2026-12-23 用户要求：**不限制每天只排一次**，人工可以反复排（自动排期仍是每天一次）。
    一天多批就得让同一 (店铺,日) 有多行；SQLite 改不了主键，只能整表重建。
    """
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(flywheel_days)")}
    if not columns or "seq" in columns:
        return False
    connection.executescript("""
        CREATE TABLE flywheel_days_new (
            shop_id TEXT NOT NULL REFERENCES shops(shop_id),
            day TEXT NOT NULL,
            seq INTEGER NOT NULL DEFAULT 1,
            plan TEXT NOT NULL,
            run_id TEXT UNIQUE,
            phase TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (shop_id, day, seq)
        );
        INSERT INTO flywheel_days_new (shop_id, day, seq, plan, run_id, phase, detail,
                                       created_at, updated_at)
            SELECT shop_id, day, 1, plan, run_id, phase, detail, created_at, updated_at
            FROM flywheel_days;
        DROP TABLE flywheel_days;
        ALTER TABLE flywheel_days_new RENAME TO flywheel_days;
    """)
    return True


def bootstrap():
    db.DATA.mkdir(parents=True, exist_ok=True)
    with db.connect() as connection:
        connection.executescript(db.SCHEMA)
        for table, definitions in ADDED_COLUMNS.items():
            _add_missing_columns(connection, table, definitions)
        _migrate_flywheel_day_seq(connection)
        # 这些表是"用到才建"的：全新安装时如果没人先调它们，看板聚合会 500（no such table）
        from . import buyershow, videos
        buyershow.ensure_tables(connection)
        videos.ensure_tables(connection)
        jimeng.initialize(connection)
        specs.seed(connection)
        _seed_shops(connection)
        _seed_settings(connection)
        _seed_readiness(connection)
        _migrate_legacy_jobs(connection)
        for row in connection.execute("SELECT shop_id FROM shops").fetchall():
            channels.ensure(connection, row["shop_id"])
    return True


def _seed_shops(connection):
    catalog = flow.catalog()
    shops = {}
    for product_id, item in catalog.items():
        shops.setdefault(item.get("shop") or "", set()).add(product_id)
    connection.execute(
        "INSERT OR IGNORE INTO shops VALUES (?, ?, ?, ?, ?)",
        (const.DEFAULT_SHOP, "本机默认店铺", "", "继承 products.csv 的款号映射", db.now()))
    connection.execute(
        "INSERT OR IGNORE INTO shops VALUES (?, ?, ?, ?, ?)",
        ("basichouse_jituan", "BASICHOUSE 百家好集团旗舰店", "183654511", "集团店浏览器环境", db.now()))
    connection.execute(
        "UPDATE shops SET platform_shop_id=? WHERE shop_id='basichouse_jituan' AND platform_shop_id=''",
        ("183654511",))
    for product_id, item in catalog.items():
        style = (item.get("style_id") or "").strip()
        if style:
            connection.execute(
                "INSERT OR IGNORE INTO style_mappings VALUES (?, ?, ?, ?)",
                (const.DEFAULT_SHOP, product_id, style, db.now()))
    # 集团店与默认店铺共享商品池的款号映射（商品 ID + 款号是唯一业务主键）
    connection.execute(
        """INSERT OR IGNORE INTO style_mappings (shop_id, product_id, style_code, updated_at)
        SELECT 'basichouse_jituan', product_id, style_code, updated_at FROM style_mappings WHERE shop_id='local'""")


def _seed_settings(connection):
    for key, value in const.DEFAULTS.items():
        connection.execute(
            "INSERT OR IGNORE INTO settings VALUES (?, ?, ?)",
            (key, json.dumps(value, ensure_ascii=False), db.now()))


def _seed_readiness(connection):
    for shop in connection.execute("SELECT shop_id FROM shops").fetchall():
        for module, items in READINESS_TEMPLATE.items():
            for index, (result, evidence, fallback) in items.items():
                connection.execute(
                    """INSERT OR IGNORE INTO readiness_checks
                    (shop_id, module, check_item, result, evidence, fallback_behavior, blocker_reason,
                     owner, planned_resolve_date, checked_at)
                    VALUES (?, ?, ?, ?, ?, ?, '', '', '', ?)""",
                    (shop["shop_id"], module, index, result, evidence, fallback, db.now()))


def _position_for(channel, position):
    if position:
        return position
    return {"basic": "main", "guanghe": "guangguang", "soutui": "micro_detail"}.get(channel, "main")


def _module_for(module, channel):
    if module in const.MODULE_CODES:
        return module
    if module == "搜推素材运营":
        return "soutui"
    return {"guanghe": "content", "basic": "soutui", "soutui": "soutui"}.get(channel, "soutui")


def _migrate_legacy_jobs(connection):
    """把旧版 jobs 表迁移到 V2.4 tasks（保留原表以便回滚）。"""
    try:
        legacy = connection.execute("SELECT * FROM jobs").fetchall()
    except sqlite3.OperationalError:
        return
    if not legacy:
        return
    status_map = {
        "queued": "pending", "finding": "fetching", "generating": "generating", "starting_ai": "generating",
        "jimeng_processing": "generating", "credit_required": "credit_required", "ready": "ready",
        "sending": "publishing", "unknown": "unknown", "failed": "failed", "submitted": "submitted",
        "published": "published", "FAILED_NEEDS_ATTENTION": "needs_attention",
    }
    migrated = 0
    for row in legacy:
        row = dict(row)
        if connection.execute("SELECT 1 FROM tasks WHERE id=?", (row["id"],)).fetchone():
            continue
        position = _position_for(row["channel"], row.get("position_type") or "")
        module = _module_for(row.get("module") or "", row["channel"])
        shop_id = row.get("shop_id") or const.DEFAULT_SHOP
        style_code = row.get("style_code") or row.get("style_id") or ""
        if not style_code:
            mapping = connection.execute(
                "SELECT style_code FROM style_mappings WHERE shop_id=? AND product_id=?",
                (shop_id, row["product_id"])).fetchone()
            style_code = mapping["style_code"] if mapping else f"LEGACY-{row['product_id']}"
        status = status_map.get(row["status"], "failed")
        caption = ""
        package = db.DATA / "output" / row["id"] / (row.get("asset") or "") / "package.zip"
        if package.is_file():
            import zipfile

            try:
                with zipfile.ZipFile(package) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    caption = str(manifest.get("caption") or "")
            except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                caption = ""
        connection.execute(
            """INSERT INTO tasks (id, shop_id, product_id, style_code, module, position_type, spec_id, status,
            priority, daily_quota, channel_pref, switch_count, channel_history, terminal_reason, generator, batch_id,
            variant_id, variant_config, ratio, duration_target, title, style_id, source, image_count, asset, notes,
            receipt, remote_id, retry_count, publish_channel, publish_requested, ai_label, caption, tags, product_ids,
            created_at, updated_at, published_at)
            VALUES (?,?,?,?,?,?,?,?,50,1,?,?,?,?,?,?,'','{}','',NULL,?,?,?,?,?,?,?,?,0,?,0,?,?, '[]','[]',?,?,?)""",
            (row["id"], shop_id, row["product_id"], style_code, module, position,
             specs.spec_id(position), status, row.get("channel_pref") or "",
             int(row.get("switch_count") or 0), row.get("channel_history") or "[]",
             row.get("terminal_reason") or "", row.get("generator") or "template",
             row.get("batch_id") or "", row.get("title") or "", row.get("style_id") or "",
             row.get("source") or "", int(row.get("image_count") or 0), row.get("asset") or "",
             row.get("notes") or "", row.get("receipt") or "", row.get("remote_id") or "",
             row["channel"], 1 if row.get("generator") in ("jimeng", "seedance") else 0,
             caption or f"{(row.get('title') or '商品展示')[:15]}｜素材展示",
             row["created_at"], row.get("updated_at") or row["created_at"],
             row["updated_at"] if status == "published" else ""))
        if row.get("batch_id"):
            connection.execute(
                "UPDATE jimeng_jobs SET job_id=? WHERE job_id=?", (row["id"], row["id"]))
        migrated += 1
    if migrated:
        LOGGER.info("已迁移 %s 个旧版任务到 V2.4 数据模型", migrated)
