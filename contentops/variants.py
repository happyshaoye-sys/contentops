"""变体矩阵：生成前的变体轨道分配、画面组成与文案生成。"""

from __future__ import annotations

import hashlib
import json
import re

from . import const
from .media import FRAMINGS

MOTIONS = ("push_in", "pan_lr", "pan_rl", "zoom_out", "tilt_up")
MOTION_LABEL = {
    "push_in": "缓慢推进",
    "pan_lr": "从左到右平移",
    "pan_rl": "从右到左平移",
    "zoom_out": "缓慢拉远",
    "tilt_up": "自下而上摇镜",
}
RHYTHM_SECONDS = {"fast": 1.6, "medium": 2.4, "slow": 3.4}

MARKETING = re.compile(
    r"(用户评价|累计评价|已售|销量|包邮|秒杀|直播|预售|新品|爆款|正品|特价|满减|优惠券|券后|到手价|"
    r"下单|拍下|立即|点击|收藏|关注|咨询|客服|天猫|淘宝|旗舰店|专营店|专卖店|\d+\+|￥|¥|\*)"
)


def _digest(value: str) -> int:
    return int(hashlib.sha256(value.encode("utf-8")).hexdigest()[:12], 16)


def allocate(index: int, position_type: str, *, salt: str = "", excluded: tuple = ()) -> dict:
    """按序号在变体矩阵上取一条轨道；同一商品不同序号得到不同组合。"""
    config = {}
    for dimension, label, options, labels in const.VARIANT_DIMENSIONS:
        choices = [
            (option, name) for option, name in zip(options, labels) if f"{dimension}:{option}" not in excluded
        ] or list(zip(options, labels))
        pick = (_digest(f"{salt}|{position_type}|{dimension}") + index) % len(choices)
        option, name = choices[pick]
        config[dimension] = {"code": option, "label": name}
    config["position_type"] = position_type
    return config


def describe(config: dict) -> str:
    parts = [value["label"] for key, value in config.items() if isinstance(value, dict) and "label" in value]
    return " · ".join(parts)


def frame_plan(config: dict, mains: list, details: list, seconds: int) -> list:
    """按画面组成、节奏与取景，把素材排成 [(图片, 秒数, 运镜, 取景)] 的帧计划。"""
    composition = (config.get("composition") or {}).get("code", "main_rotation")
    rhythm = (config.get("rhythm") or {}).get("code", "medium")
    mains = list(mains)
    details = list(details)
    if composition == "detail_slice" and details:
        selected = details[:4] or mains[:4]
    elif composition == "mixed" and details:
        selected = []
        for position in range(max(len(mains), len(details))):
            if position < len(mains):
                selected.append(mains[position])
            if position < len(details) and len(selected) < 4:
                selected.append(details[position])
        selected = selected[:4]
    elif composition == "cover_first":
        tail = (details or mains[1:])[:3]
        selected = [mains[0], *tail] if mains else tail
    else:
        selected = mains[:4]
    selected = [image for image in selected if image is not None]
    if not selected:
        raise ValueError("没有可用素材帧。")

    fingerprint = json.dumps(config, sort_keys=True, ensure_ascii=False)
    # 画面组成轮转：同一批素材按变体序号换顺序，避免两次生成出同一支片。
    rotation = _digest(fingerprint) % len(selected)
    selected = selected[rotation:] + selected[:rotation]

    per = max(1.0, float(seconds) / len(selected))
    base = RHYTHM_SECONDS.get(rhythm, 2.4)
    weights = [base]
    for step in range(1, len(selected)):
        weights.append(base * (0.85 if step % 2 else 1.15))
    total = sum(weights)
    plan = []
    offset = _digest(fingerprint) % len(MOTIONS)
    framing_offset = _digest(fingerprint + "|framing") % len(FRAMINGS)
    for position, image in enumerate(selected):
        share = max(1.0, round(per * len(weights) * weights[position] / total, 2))
        framing = FRAMINGS[(framing_offset + position) % len(FRAMINGS)]
        plan.append((image, share, MOTIONS[(offset + position) % len(MOTIONS)], framing))
    # 对齐总时长，误差补到最后一帧
    drift = float(seconds) - sum(item[1] for item in plan)
    if abs(drift) > 0.05 and plan:
        image, share, motion, framing = plan[-1]
        plan[-1] = (image, max(1.0, round(share + drift, 2)), motion, framing)
    return plan


def clean_title(title: str, limit: int = 15) -> str:
    text = MARKETING.sub(" ", title or "")
    text = re.sub(r"[|｜/、,，。;；:：!！?？\[\]【】()（）\"'“”]+", " ", text)
    text = re.sub(r"\s+", "", text)
    return text[:limit]


def caption_for(module: str, title: str, position_type: str, config: dict) -> str:
    base = clean_title(title, 15) or "本季上新"
    script = (config.get("script") or {}).get("code", "selling")
    tails = {
        "pain": "解决日常搭配难题",
        "scene": "通勤出游都好穿",
        "selling": "细节经得起近看",
        "compare": "上身对比更直观",
    }
    head = {
        "follow": "关注上新",
        "newproduct": "新品首发",
        "content": "内容种草",
        "soutui": "素材展示",
        "opportunity": "趋势好物",
    }.get(module, "素材展示")
    tail = tails.get(script, "细节经得起近看")
    text = f"{base}｜{head} {tail}"
    return text[:80]


def tags_for(module: str, title: str, position_type: str, config: dict) -> list:
    tokens = [token for token in re.split(r"[\s,，、/|｜]+", clean_title(title, 30)) if 1 < len(token) <= 8]
    base = {
        "guangguang": ["穿搭", "好物分享"],
        "main": ["主图视频", "商品展示"],
        "detail": ["详情展示", "细节实拍"],
        "micro_detail": ["实拍", "上身效果"],
        "subscription": ["上新", "关注有礼"],
    }.get(position_type, ["商品展示"])
    rhythm = (config.get("rhythm") or {}).get("label")
    tags = []
    for tag in [*base, *tokens[:3]]:
        if tag and tag not in tags:
            tags.append(tag)
    if rhythm and len(tags) < 5:
        tags.append(rhythm)
    # 渠道上限：逛逛 1–6 个，光合最多 6 个
    return tags[:6]


def matrix_view() -> list:
    return [
        {
            "dimension": dimension,
            "label": label,
            "options": [{"code": code, "label": name} for code, name in zip(options, labels)],
        }
        for dimension, label, options, labels in const.VARIANT_DIMENSIONS
    ]
