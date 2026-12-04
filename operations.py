"""V2.4 task identity, material provenance, and P0 readiness records."""

import csv
import io
import json
import re
from datetime import datetime, timezone
from uuid import uuid4


REVISION = "V2.4"
MAX_VIDEO_SECONDS = 12
DEFAULT_SHOP = "local"
SHOP_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
BATCH_KEY = re.compile(r"[\w.-]{1,64}\Z")
ITEM_ID = re.compile(r"[0-9]{6,20}\Z")

# Unknown bounds stay null until a shop and position complete their checks.
SPECS = (
    ("guangguang", "逛逛短视频", 5, 900, None, ["1:1", "3:4", "9:16", "16:9"], ""),
    ("main", "主图视频", None, 60, MAX_VIDEO_SECONDS, ["3:4", "1:1", "16:9"], ""),
    ("detail", "详情页短视频", None, 60, 15, ["1:1", "3:4", "16:9"], ""),
    ("micro_detail", "微详情视频", 5, None, 15, ["1:1", "3:4", "9:16", "16:9"], "需与主图及其他微详情去重，禁止幻灯片式内容。"),
    ("subscription", "订阅视频", 12, 600, 60, ["1:1", "3:4", "9:16", "16:9"], "推荐 60–180 秒。"),
)

CHECKS = (
    (1, "数据读取", "未验证", "尚未完成授权商品读取实测。"),
    (2, "正式授权", "未验证", "店铺授权需在获授权商品上实测。"),
    (3, "目标操作", "未验证", "发布操作尚未验证。"),
    (4, "结果回查", "未验证", "尚未验证发布回执和状态回查。"),
    (5, "额度与频率", "未验证", "以店铺应用实际可用额度为准。"),
    (6, "失效处理", "待实测", "读取授权失效时暂停该店铺的读取通道。"),
)

JOB_FIELDS = {
    "id": "TEXT PRIMARY KEY", "product_id": "TEXT NOT NULL", "channel": "TEXT NOT NULL",
    "status": "TEXT NOT NULL", "created_at": "TEXT NOT NULL", "updated_at": "TEXT NOT NULL",
    "title": "TEXT NOT NULL DEFAULT ''", "style_id": "TEXT NOT NULL DEFAULT ''",
    "shop": "TEXT NOT NULL DEFAULT ''", "source": "TEXT NOT NULL DEFAULT ''",
    "image_count": "INTEGER NOT NULL DEFAULT 0", "generator": "TEXT NOT NULL",
    "remote_id": "TEXT NOT NULL DEFAULT ''", "receipt": "TEXT NOT NULL DEFAULT ''",
    "notes": "TEXT NOT NULL DEFAULT ''", "asset": "TEXT NOT NULL DEFAULT ''",
    "primary_refresh": "INTEGER NOT NULL DEFAULT 0", "shop_id": "TEXT NOT NULL DEFAULT 'local'",
    "style_code": "TEXT NOT NULL DEFAULT ''", "batch_id": "TEXT NOT NULL DEFAULT ''",
    "module": "TEXT NOT NULL DEFAULT ''", "position_type": "TEXT NOT NULL DEFAULT ''",
    "spec_id": "TEXT NOT NULL DEFAULT ''", "channel_pref": "TEXT NOT NULL DEFAULT ''",
    "switch_count": "INTEGER NOT NULL DEFAULT 0 CHECK (switch_count BETWEEN 0 AND 1)",
    "channel_history": "TEXT NOT NULL DEFAULT '[]'", "terminal_reason": "TEXT NOT NULL DEFAULT ''",
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def initialize(connection, products):
    definitions = ", ".join(f"{column} {definition}" for column, definition in JOB_FIELDS.items())
    old = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
    if old - set(JOB_FIELDS):
        raise RuntimeError("现有任务表含有未识别的字段，无法迁移到 V2.4。")
    if old and old != set(JOB_FIELDS):
        connection.execute(f"CREATE TABLE jobs_v24 ({definitions})")
        shared = ", ".join(column for column in JOB_FIELDS if column in old)
        connection.execute(f"INSERT INTO jobs_v24 ({shared}) SELECT {shared} FROM jobs ORDER BY rowid")
        connection.execute("DROP TABLE jobs")
        connection.execute("ALTER TABLE jobs_v24 RENAME TO jobs")
    elif not old:
        connection.execute(f"CREATE TABLE jobs ({definitions})")
    statements = (
        "CREATE UNIQUE INDEX IF NOT EXISTS legacy_job_key ON jobs(product_id, channel) WHERE batch_id = ''",
        """CREATE UNIQUE INDEX IF NOT EXISTS v24_job_key ON jobs(shop_id, product_id, style_code, position_type, batch_id)
           WHERE batch_id <> ''""",
        """CREATE TABLE IF NOT EXISTS shops (
            shop_id TEXT PRIMARY KEY, label TEXT NOT NULL, created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS style_mappings (
            shop_id TEXT NOT NULL, product_id TEXT NOT NULL, style_code TEXT NOT NULL,
            updated_at TEXT NOT NULL, PRIMARY KEY (shop_id, product_id))""",
        """CREATE TABLE IF NOT EXISTS video_specs (
            spec_id TEXT PRIMARY KEY, rule_version TEXT NOT NULL, position_type TEXT NOT NULL,
            label TEXT NOT NULL, duration_min INTEGER, duration_max INTEGER, duration_recommended INTEGER,
            aspect_ratios TEXT NOT NULL, min_resolution INTEGER NOT NULL, extra_rules TEXT NOT NULL,
            default_width INTEGER, default_height INTEGER,
            UNIQUE (rule_version, position_type))""",
        """CREATE TABLE IF NOT EXISTS channel_states (
            shop_id TEXT NOT NULL, channel TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('CLOSED', 'OPEN', 'HALF_OPEN')),
            reason TEXT NOT NULL, open_since TEXT, cooldown_until TEXT, half_open_test_task TEXT,
            updated_at TEXT NOT NULL, PRIMARY KEY (shop_id, channel))""",
        """CREATE TABLE IF NOT EXISTS execution_logs (
            exec_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT NOT NULL, channel TEXT NOT NULL,
            action TEXT NOT NULL, status TEXT NOT NULL, error_type TEXT NOT NULL, created_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS logs_task ON execution_logs(task_id, created_at)",
        """CREATE TABLE IF NOT EXISTS readiness_checks (
            shop_id TEXT NOT NULL, module TEXT NOT NULL, check_item INTEGER NOT NULL,
            result TEXT NOT NULL, evidence TEXT NOT NULL, checked_at TEXT NOT NULL,
            PRIMARY KEY (shop_id, module, check_item))""",
        """CREATE TABLE IF NOT EXISTS material_assets (
            asset_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, shop_id TEXT NOT NULL, product_id TEXT NOT NULL,
            style_code TEXT NOT NULL, asset_type TEXT NOT NULL, source_level TEXT NOT NULL,
            reference TEXT NOT NULL, sha256 TEXT NOT NULL, version TEXT NOT NULL, created_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS assets_task ON material_assets(task_id, version)",
    )
    for statement in statements:
        connection.execute(statement)
    connection.execute("INSERT OR IGNORE INTO shops VALUES (?, ?, ?)", (DEFAULT_SHOP, "本机默认店铺", now()))
    connection.executemany("INSERT OR IGNORE INTO style_mappings VALUES (?, ?, ?, ?)", [
        (DEFAULT_SHOP, product_id, item["style_id"], now())
        for product_id, item in products.items() if item.get("style_id")
    ])
    connection.executemany("INSERT OR IGNORE INTO video_specs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (f"{REVISION}:{key}", REVISION, key, label, minimum, maximum, advised, json.dumps(ratios), 720, rules,
         1080 if key == "main" else None, 1440 if key == "main" else None)
        for key, label, minimum, maximum, advised, ratios, rules in SPECS
    ])
    connection.execute("""UPDATE video_specs SET duration_recommended=?
        WHERE spec_id=? AND duration_recommended>?""", (MAX_VIDEO_SECONDS, f"{REVISION}:main", MAX_VIDEO_SECONDS))


def parse_mappings(value):
    if not isinstance(value, str):
        raise ValueError("请填写商品 ID 和款号的 CSV。")
    reader = csv.DictReader(io.StringIO(value.lstrip("\ufeff")), strict=True)
    if reader.fieldnames not in (["item_id", "style_code"], ["商品ID", "款号编码"]):
        raise ValueError("CSV 表头应为 item_id,style_code。")
    mappings = {}
    for row in reader:
        item, style = ((row.get(column) or "").strip() for column in reader.fieldnames)
        if None in row or not ITEM_ID.fullmatch(item) or not BATCH_KEY.fullmatch(style):
            raise ValueError(f"CSV 第 {reader.line_num} 行的商品 ID 或款号无效。")
        if item in mappings and mappings[item] != style:
            raise ValueError(f"CSV 第 {reader.line_num} 行的款号与前文冲突。")
        mappings[item] = style
    if not 1 <= len(mappings) <= 300:
        raise ValueError("一次可导入 1–300 个商品款号映射。")
    return mappings


def log(connection, shop_id, channel, action, status, *, task_id=None, error_type=""):
    connection.execute("INSERT INTO execution_logs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (uuid4().hex, task_id, shop_id, channel, action, status, error_type, now()))


def set_check(connection, shop_id, check_item, result, evidence):
    connection.execute("""INSERT INTO readiness_checks VALUES (?, '搜推素材运营', ?, ?, ?, ?)
        ON CONFLICT(shop_id, module, check_item) DO UPDATE SET result=excluded.result,
        evidence=excluded.evidence, checked_at=excluded.checked_at""", (shop_id, check_item, result, evidence, now()))


def checks(connection, shop_id):
    records = {row["check_item"]: dict(row) for row in connection.execute(
        "SELECT check_item, result, evidence, checked_at FROM readiness_checks WHERE shop_id = ? AND module = '搜推素材运营'",
        (shop_id,),
    )}
    return [dict(records.get(number, {"check_item": number, "result": result, "evidence": evidence, "checked_at": None}),
                 label=label) for number, label, result, evidence in CHECKS]


def save_assets(connection, job, assets, version):
    connection.executemany("INSERT INTO material_assets VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        (uuid4().hex, job["id"], job["shop_id"], job["product_id"], job["style_code"],
         material["asset_type"], material["source_level"], material["reference"], material["sha256"], version, now())
        for material in assets
    ])
