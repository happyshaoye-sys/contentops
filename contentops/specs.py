"""4.9 视频规格矩阵：时长、画幅、清晰度的唯一权威定义（配置化）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from . import const

# 每个内容位置：时长下限/上限/推荐、允许画幅、默认画幅、附加规则
POSITION_SPECS = (
    ("guangguang", "逛逛短视频", 5, 900, 30, ("1:1", "3:4", "9:16", "16:9"), "3:4",
     "长视频主要承载位置，5 秒–15 分钟。"),
    ("main", "主图视频", 5, 60, 15, ("3:4", "1:1", "16:9"), "3:4",
     "建议 15 秒，最长 60 秒；主图位不使用 9:16，9:16 在商品详情页主图位不展示。"),
    ("detail", "详情页短视频", 5, 60, 15, ("1:1", "3:4", "16:9"), "3:4",
     "建议 15 秒，最长 60 秒；不含 9:16。"),
    ("micro_detail", "微详情视频", 5, None, 15, ("1:1", "3:4", "9:16", "16:9"), "3:4",
     "5 秒及以上、尽量 15 秒以上，无 15 秒上限；需与主图视频及其他微详情视频去重，禁止幻灯片式内容。"),
    ("subscription", "订阅视频", 12, 600, 90, ("1:1", "3:4", "9:16", "16:9"), "3:4",
     "12 秒–10 分钟，推荐 1–3 分钟，关注/订阅场景。"),
)

RATIO_SIZES = {
    "3:4": (1080, 1440),
    "1:1": (1080, 1080),
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "4:3": (1440, 1080),
}

# 本机渲染时长上限：短版位置一次生成不超过 12 秒，避免自动成片过长
RENDER_CAP = {"main": 12, "detail": 12, "micro_detail": 12, "guangguang": 30, "subscription": 30}


def spec_id(position_type: str) -> str:
    return f"{const.REVISION}:{position_type}"


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def seed(connection):
    """把矩阵写入 video_specs。

    只补齐缺失字段（NULL），**不覆盖人工修改过的值** —— 服务重启不会把你的规格改回文档默认值。
    需要回到文档默认值时，用 reset_position() / reset_all()。
    """
    for position, label, low, high, advised, ratios, default_ratio, rules in POSITION_SPECS:
        width, height = RATIO_SIZES[default_ratio]
        connection.execute(
            """INSERT INTO video_specs
            (spec_id, rule_version, position_type, label, duration_min, duration_max, duration_recommended,
             aspect_ratios, default_ratio, min_resolution, default_width, default_height, extra_rules, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 720, ?, ?, ?, ?)
            ON CONFLICT(spec_id) DO UPDATE SET
                label=excluded.label,
                duration_min=COALESCE(video_specs.duration_min, excluded.duration_min),
                duration_max=COALESCE(video_specs.duration_max, excluded.duration_max),
                duration_recommended=COALESCE(video_specs.duration_recommended, excluded.duration_recommended),
                aspect_ratios=excluded.aspect_ratios,
                min_resolution=COALESCE(video_specs.min_resolution, excluded.min_resolution),
                default_width=COALESCE(video_specs.default_width, excluded.default_width),
                default_height=COALESCE(video_specs.default_height, excluded.default_height),
                extra_rules=excluded.extra_rules,
                updated_at=excluded.updated_at""",
            (spec_id(position), const.REVISION, position, label, low, high, advised,
             json.dumps(list(ratios)), default_ratio, width, height, rules, _stamp()),
        )


def document_defaults(position_type: str) -> dict:
    """文档 4.9 的原始口径，用于「恢复默认值」。"""
    for position, label, low, high, advised, ratios, default_ratio, rules in POSITION_SPECS:
        if position == position_type:
            width, height = RATIO_SIZES[default_ratio]
            return {
                "label": label, "duration_min": low, "duration_max": high,
                "duration_recommended": advised, "aspect_ratios": list(ratios),
                "default_ratio": default_ratio, "min_resolution": 720,
                "default_width": width, "default_height": height, "extra_rules": rules,
            }
    raise ValueError(f"未知内容位置：{position_type}")


def reset_position(connection, position_type):
    defaults = document_defaults(position_type)
    connection.execute(
        """UPDATE video_specs SET label=?, duration_min=?, duration_max=?, duration_recommended=?,
        aspect_ratios=?, default_ratio=?, min_resolution=?, default_width=?, default_height=?,
        extra_rules=?, updated_at=? WHERE spec_id=?""",
        (defaults["label"], defaults["duration_min"], defaults["duration_max"], defaults["duration_recommended"],
         json.dumps(defaults["aspect_ratios"]), defaults["default_ratio"], defaults["min_resolution"],
         defaults["default_width"], defaults["default_height"], defaults["extra_rules"], _stamp(),
         spec_id(position_type)),
    )
    return get(connection, position_type)


def rows(connection):
    records = []
    for row in connection.execute("SELECT * FROM video_specs WHERE rule_version=? ORDER BY rowid", (const.REVISION,)):
        record = dict(row)
        record["aspect_ratios"] = json.loads(record["aspect_ratios"])
        record["duration_max"] = record["duration_max"] or None
        records.append(record)
    return records


def get(connection, position_type):
    row = connection.execute("SELECT * FROM video_specs WHERE spec_id=?", (spec_id(position_type),)).fetchone()
    if row is None:
        return None
    record = dict(row)
    record["aspect_ratios"] = json.loads(record["aspect_ratios"])
    record["duration_max"] = record["duration_max"] or None
    return record


def plan(connection, position_type, *, ratio=None, duration=None):
    """按位置取规格：返回套用后的时长、画幅与像素尺寸。"""
    spec = get(connection, position_type)
    if spec is None:
        raise ValueError(f"未知内容位置：{position_type}")
    chosen = ratio or spec["default_ratio"]
    if chosen not in spec["aspect_ratios"]:
        raise ValueError(f"{spec['label']} 不接受 {chosen} 画幅，允许 {('/'.join(spec['aspect_ratios']))}。")
    cap = RENDER_CAP.get(position_type, 12)
    advised = spec["duration_recommended"] or spec["duration_min"] or cap
    target = int(duration or advised)
    target = max(spec["duration_min"] or 5, min(target, cap))
    if spec["duration_max"]:
        target = min(target, spec["duration_max"])
    width, height = RATIO_SIZES.get(chosen, RATIO_SIZES["3:4"])
    return {
        "spec_id": spec["spec_id"],
        "position_type": position_type,
        "label": spec["label"],
        "ratio": chosen,
        "width": width,
        "height": height,
        "duration": target,
        "duration_min": spec["duration_min"],
        "duration_max": spec["duration_max"],
        "min_resolution": spec["min_resolution"],
        "rules": spec["extra_rules"],
    }


def validate(spec, *, duration, width, height, ratio=None):
    """发布前规格校验：不满足目标位置时返回原因。"""
    if not spec:
        return "目标位置缺少规格定义。"
    problems = []
    if duration is not None:
        if spec["duration_min"] and duration + 0.5 < spec["duration_min"]:
            problems.append(f"时长 {duration:.1f} 秒低于 {spec['label']} 下限 {spec['duration_min']} 秒")
        if spec["duration_max"] and duration - 0.5 > spec["duration_max"]:
            problems.append(f"时长 {duration:.1f} 秒超过 {spec['label']} 上限 {spec['duration_max']} 秒")
    if ratio and ratio not in spec["aspect_ratios"]:
        problems.append(f"{spec['label']} 不支持 {ratio} 画幅（允许 {'/'.join(spec['aspect_ratios'])}）")
    if width and height and min(width, height) < spec["min_resolution"]:
        problems.append(f"清晰度 {width}×{height} 低于 {spec['min_resolution']}P 要求")
    return "；".join(problems) or ""


def compatible_positions(spec_list, *, ratio, duration, width, height):
    """跨位置复用校验：一条成片可满足哪些位置的最严约束（4.9 跨位置复用规则）。"""
    accepted = []
    for spec in spec_list:
        if not validate(spec, duration=duration, width=width, height=height, ratio=ratio):
            accepted.append(spec["position_type"])
    return accepted
