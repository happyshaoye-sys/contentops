"""SQLite 落地：V2.4 全量数据模型、设置项与旧版任务迁移。"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import const

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("CONTENT_DATA_DIR") or ROOT / "data").resolve()
DB_PATH = DATA / "jobs.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS shops (
    shop_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    platform_shop_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS style_mappings (
    shop_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    style_code TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (shop_id, product_id)
);

CREATE TABLE IF NOT EXISTS video_specs (
    spec_id TEXT PRIMARY KEY,
    rule_version TEXT NOT NULL,
    position_type TEXT NOT NULL,
    label TEXT NOT NULL,
    duration_min INTEGER,
    duration_max INTEGER,
    duration_recommended INTEGER,
    aspect_ratios TEXT NOT NULL,
    default_ratio TEXT NOT NULL DEFAULT '3:4',
    min_resolution INTEGER NOT NULL DEFAULT 720,
    default_width INTEGER,
    default_height INTEGER,
    extra_rules TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE (rule_version, position_type)
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    style_code TEXT NOT NULL,
    module TEXT NOT NULL,
    position_type TEXT NOT NULL,
    spec_id TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50,
    daily_quota INTEGER NOT NULL DEFAULT 1,
    channel_pref TEXT NOT NULL DEFAULT '',
    switch_count INTEGER NOT NULL DEFAULT 0,
    channel_history TEXT NOT NULL DEFAULT '[]',
    terminal_reason TEXT NOT NULL DEFAULT '',
    generator TEXT NOT NULL DEFAULT 'template',
    batch_id TEXT NOT NULL DEFAULT '',
    variant_id TEXT NOT NULL DEFAULT '',
    variant_config TEXT NOT NULL DEFAULT '{}',
    ratio TEXT NOT NULL DEFAULT '',
    duration_target INTEGER,
    title TEXT NOT NULL DEFAULT '',
    style_id TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    image_count INTEGER NOT NULL DEFAULT 0,
    asset TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    receipt TEXT NOT NULL DEFAULT '',
    remote_id TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    publish_channel TEXT NOT NULL DEFAULT '',
    publish_requested INTEGER NOT NULL DEFAULT 0,
    ai_label INTEGER NOT NULL DEFAULT 0,
    caption TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    product_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    published_at TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS task_identity ON tasks
    (shop_id, product_id, style_code, position_type, batch_id);
CREATE INDEX IF NOT EXISTS task_status ON tasks(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS task_product ON tasks(product_id, position_type);

CREATE TABLE IF NOT EXISTS task_events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    from_status TEXT NOT NULL DEFAULT '',
    to_status TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_task ON task_events(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    shop_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    style_code TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    source_level TEXT NOT NULL,
    reference TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS asset_task ON assets(task_id, version);

CREATE TABLE IF NOT EXISTS generations (
    generation_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    model_channel TEXT NOT NULL,
    variant_config TEXT NOT NULL DEFAULT '{}',
    position_type TEXT NOT NULL,
    spec_applied TEXT NOT NULL DEFAULT '{}',
    cost REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    output_asset_id TEXT NOT NULL DEFAULT '',
    error_type TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS generation_task ON generations(task_id, started_at DESC);

CREATE TABLE IF NOT EXISTS fingerprints (
    asset_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    frames TEXT NOT NULL,
    frame_count INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checks (
    check_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL DEFAULT '',
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    similarity_score REAL NOT NULL DEFAULT 0,
    threshold REAL NOT NULL DEFAULT 0,
    check_result TEXT NOT NULL,
    compared_with TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS check_task ON checks(task_id, created_at DESC);

CREATE TABLE IF NOT EXISTS publishes (
    publish_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    shop_id TEXT NOT NULL DEFAULT '',
    asset_id TEXT NOT NULL DEFAULT '',
    publish_channel TEXT NOT NULL,
    position_type TEXT NOT NULL,
    exec_channel TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    receipt TEXT NOT NULL DEFAULT '',
    error_type TEXT NOT NULL DEFAULT '',
    ai_label INTEGER NOT NULL DEFAULT 0,
    caption TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    published_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS publish_task ON publishes(task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS publish_day ON publishes(published_at);

CREATE TABLE IF NOT EXISTS channel_states (
    shop_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    open_since TEXT,
    cooldown_until TEXT,
    half_open_test_task TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (shop_id, channel)
);

CREATE TABLE IF NOT EXISTS shop_guard (
    shop_id TEXT PRIMARY KEY,
    suspended INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    since TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS switch_log (
    switch_id TEXT PRIMARY KEY,
    shop_id TEXT NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    from_channel TEXT NOT NULL,
    to_channel TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS switch_shop ON switch_log(shop_id, created_at DESC);

CREATE TABLE IF NOT EXISTS execution_logs (
    exec_id TEXT PRIMARY KEY,
    task_id TEXT,
    shop_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    error_type TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    switch_from TEXT NOT NULL DEFAULT '',
    switch_to TEXT NOT NULL DEFAULT '',
    is_terminal INTEGER NOT NULL DEFAULT 0,
    alert_sent INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS log_task ON execution_logs(task_id, created_at DESC);
CREATE INDEX IF NOT EXISTS log_shop ON execution_logs(shop_id, created_at DESC);

CREATE TABLE IF NOT EXISTS readiness_checks (
    shop_id TEXT NOT NULL,
    module TEXT NOT NULL,
    check_item INTEGER NOT NULL,
    result TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    fallback_behavior TEXT NOT NULL DEFAULT '',
    blocker_reason TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    planned_resolve_date TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL,
    PRIMARY KEY (shop_id, module, check_item)
);

CREATE TABLE IF NOT EXISTS rpa_queue (
    rpa_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    shop_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    claimed_at TEXT,
    claimed_by TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rpa_status ON rpa_queue(status, created_at);
CREATE INDEX IF NOT EXISTS rpa_action_created ON rpa_queue(action, created_at);
CREATE INDEX IF NOT EXISTS rpa_soutui_run ON rpa_queue(json_extract(payload,'$.buyershow.run_id'), updated_at)
    WHERE action='soutui_image' AND status IN ('failed','done') AND json_valid(payload);
-- 商机每行要查最近的派单/接单，避免逐行解析整个历史队列的 JSON。
CREATE INDEX IF NOT EXISTS rpa_submission ON rpa_queue(json_extract(payload,'$.submission_id'), updated_at DESC)
    WHERE json_valid(payload) AND json_extract(payload,'$.submission_id') IS NOT NULL;

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    level TEXT NOT NULL,
    kind TEXT NOT NULL,
    shop_id TEXT NOT NULL DEFAULT '',
    task_id TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    acked_at TEXT
);
CREATE INDEX IF NOT EXISTS alert_open ON alerts(created_at DESC);

CREATE TABLE IF NOT EXISTS metrics_daily (
    metric_date TEXT NOT NULL,
    shop_id TEXT NOT NULL,
    position_type TEXT NOT NULL,
    published INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    clicks INTEGER NOT NULL DEFAULT 0,
    interactions INTEGER NOT NULL DEFAULT 0,
    featured INTEGER NOT NULL DEFAULT 0,
    conversion REAL NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (metric_date, shop_id, position_type)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 批量提报类模块（商机发现 / 新品运营）的候选池与台账
CREATE TABLE IF NOT EXISTS submissions (
    submission_id TEXT PRIMARY KEY,
    module TEXT NOT NULL,
    shop_id TEXT NOT NULL,
    target_key TEXT NOT NULL,
    target_label TEXT NOT NULL DEFAULT '',
    item_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'candidate',
    receipt TEXT NOT NULL DEFAULT '',
    labels INTEGER NOT NULL DEFAULT 0,
    match_count INTEGER NOT NULL DEFAULT 0,
    matched_items TEXT NOT NULL DEFAULT '[]',
    page_index INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    -- 真正提交给平台的时间与件数：今日已提报/额度要按这个算，
    -- 台账行的 created_at 是首次匹配时间，用它统计会把今天提报的漏掉
    submitted_at TEXT NOT NULL DEFAULT '',
    item_count INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS submission_identity ON submissions (shop_id, module, target_key, item_id);
CREATE INDEX IF NOT EXISTS submission_status ON submissions (module, shop_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS flywheel_policy (
    shop_id TEXT PRIMARY KEY REFERENCES shops(shop_id),
    auto INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS flywheel_days (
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
CREATE TABLE IF NOT EXISTS flywheel_gmv (
    shop_id TEXT NOT NULL REFERENCES shops(shop_id),
    day TEXT NOT NULL,
    product_id TEXT NOT NULL,
    gmv TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (shop_id, day, product_id)
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")


@contextmanager
def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=20)
    connection.row_factory = sqlite3.Row
    # 每次连接都写 PRAGMA journal_mode=WAL 要拿写锁：别的连接正在写长事务时，
    # 新连接会卡在这句上（页面就转圈）。先读一下，已经是 wal 就别再写（2026-12-22）。
    try:
        mode = connection.execute("PRAGMA journal_mode").fetchone()
        if not mode or str(mode[0]).lower() != "wal":
            connection.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


# --------------------------------------------------------------- 设置项
def get_setting(connection, key, default=None):
    row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is None:
        return const.DEFAULTS.get(key, default)
    try:
        return json.loads(row["value"])
    except (TypeError, ValueError):
        return row["value"]


def all_settings(connection) -> dict:
    values = {key: default for key, default in const.DEFAULTS.items()}
    for row in connection.execute("SELECT key, value FROM settings"):
        try:
            values[row["key"]] = json.loads(row["value"])
        except (TypeError, ValueError):
            values[row["key"]] = row["value"]
    return values


def slow_note(text):
    """往 data/slow.log 追加一条排查信息（和 server.py 的慢请求记账同一个文件）。

    2026-12-24：图文飞轮页面偶发 30 秒才出来（slow.log 抓到一次 31.73s），
    光记总耗时看不出卡在哪 —— 慢请求里再补一段「连接等了多久 / settle 多久 / status 多久」。
    """
    try:
        path = DATA / "slow.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{now()}  {text}\n")
    except OSError:
        pass


def set_setting(connection, key, value):
    connection.execute(
        "INSERT INTO settings VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False), now()),
    )


def log(connection, shop_id, channel, action, status, *, task_id=None,
        error_type="", retry_count=0, switch_from="", switch_to="", is_terminal=0, detail=""):
    connection.execute(
        """INSERT INTO execution_logs
        (exec_id, task_id, shop_id, channel, action, status, error_type, retry_count,
         switch_from, switch_to, is_terminal, alert_sent, detail, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)""",
        (uuid4().hex, task_id, shop_id, channel, action, status, error_type, retry_count,
         switch_from, switch_to, is_terminal, detail[:2000], now()),
    )


def alert(connection, level, kind, message, *, shop_id="", task_id=""):
    connection.execute(
        "INSERT INTO alerts VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
        (uuid4().hex, level, kind, shop_id, task_id, message[:500], now()),
    )
