"""模块级硬约束（文档 5.x）：让「业务模块」不只是标签，而是真正的门禁。

- 搜推素材运营：按位置取规格 + 单位置频控（频控在 channels.publish_guard 里）
- 内容中心：标题 ≤15 字、必须带内容标签、必须关联商品 1–6 个
- 关注运营：只用订阅位、同一商品 7 天内不重复触达
- 商机发现 / 新品运营：不产出素材，走批量提报/报名，不进入生成管线（见 const.BATCH_MODULES）
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from . import const, db, variants

TITLE_LIMIT = 15
# 趋势标题末尾的「品类名词」及其别名（与素材大师同类口径：拆出修饰词后按二元字组匹配）
TREND_NOUN_GROUPS = (
    ("保暖内衣", ("保暖内衣", "保暖衣")), ("肌底衣", ("肌底衣",)), ("塑身衣", ("塑身衣",)),
    ("文胸", ("文胸", "内衣", "胸罩")), ("内衣", ("内衣", "文胸", "胸罩")), ("胸贴", ("胸贴", "乳贴")),
    ("抹胸", ("抹胸",)), ("三角裤", ("三角裤", "内裤")), ("平角裤", ("平角裤", "内裤", "安全裤")),
    ("内裤", ("内裤", "三角裤", "平角裤", "四角裤", "底裤", "安全裤")),
    ("家居服", ("家居服", "睡衣", "居家服")), ("睡衣", ("睡衣", "家居服")), ("睡裙", ("睡裙",)),
    ("睡袍", ("睡袍", "浴袍")), ("家居裤", ("家居裤", "睡裤")), ("打底衫", ("打底衫", "打底衣")),
    ("连衣裙", ("连衣裙", "裙子")), ("半身裙", ("半身裙",)), ("牛仔裤", ("牛仔裤",)),
    ("阔腿裤", ("阔腿裤",)), ("直筒裤", ("直筒裤",)), ("休闲裤", ("休闲裤",)), ("运动裤", ("运动裤",)),
    ("羽绒服", ("羽绒服", "羽绒")), ("棉服", ("棉服", "棉衣")), ("大衣", ("大衣",)), ("风衣", ("风衣",)),
    ("外套", ("外套", "夹克")), ("夹克", ("夹克", "外套")), ("卫衣", ("卫衣",)),
    ("毛衣", ("毛衣", "针织衫", "毛衫")), ("针织衫", ("针织衫", "毛衣", "毛衫")),
    ("衬衫", ("衬衫", "衬衣")), ("t恤", ("t恤", "短袖")), ("马甲", ("马甲",)), ("西装", ("西装", "西服")),
    ("套装", ("套装",)), ("背心", ("背心",)), ("吊带", ("吊带",)), ("裤", ("裤", "裤子")),
    ("裙", ("裙", "裙子")), ("衣", ("衣", "衣服")), ("鞋", ("鞋",)), ("包", ("包",)), ("帽", ("帽",)),
)

TREND_WINDOW_DAYS = 7


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "").lower())


def split_trend_title(title: str) -> dict:
    """把趋势标题拆成（修饰词字组 + 品类名词别名），用于匹配商品标题。"""
    text = _norm(title)
    noun, aliases, feature = "", (), text
    for group_noun, group_aliases in sorted(TREND_NOUN_GROUPS, key=lambda item: -len(item[0])):
        if len(text) > len(group_noun) and text.endswith(group_noun):
            noun, aliases = group_noun, group_aliases
            feature = text[: len(text) - len(group_noun)]
            break
    grams = []
    if len(feature) <= 2:
        if feature:
            grams.append(feature)
    else:
        for index in range(len(feature) - 1):
            gram = feature[index:index + 2]
            if gram not in grams:
                grams.append(gram)
    return {"title": text, "noun": noun, "aliases": aliases, "feature": feature, "grams": grams}


def trend_item_matches(split: dict, item_title: str, mode: str = "strict", threshold: float = 0.7) -> bool:
    """商品标题必须命中趋势修饰词的字组，且包含品类名词或其别名。

    strict：全部字组都要命中（素材大师口径，最保守，宁可漏也不误报）
    loose：命中比例 ≥ threshold（默认 70%）即可
    """
    text = _norm(item_title)
    if not text or not split or not split["grams"]:
        return False
    if split["noun"] and not any(alias in text for alias in split["aliases"]):
        return False
    hits = sum(1 for gram in split["grams"] if gram in text)
    if mode == "loose":
        need = max(1, int(len(split["grams"]) * float(threshold) + 0.999))
        return hits >= need
    return hits == len(split["grams"])


def explain_match(trend_title: str, item_title: str, mode: str = "strict", threshold: float = 0.7) -> dict:
    """给出「为什么命中/没命中」的可读解释，用于界面上的规则试算。"""
    split = split_trend_title(trend_title)
    text = _norm(item_title)
    hit_grams = [gram for gram in split["grams"] if gram in text]
    miss_grams = [gram for gram in split["grams"] if gram not in text]
    noun_hit = (not split["noun"]) or any(alias in text for alias in split["aliases"])
    matched = trend_item_matches(split, item_title, mode, threshold)
    reasons = []
    if not split["grams"]:
        reasons.append("趋势标题没有可用的修饰词（名词之前的字为空）")
    if miss_grams and mode == "strict":
        reasons.append("缺少字组：" + "、".join(miss_grams))
    if miss_grams and mode == "loose":
        need = max(1, int(len(split["grams"]) * float(threshold) + 0.999))
        if len(hit_grams) < need:
            reasons.append(f"字组只命中 {len(hit_grams)}/{len(split['grams'])}，低于阈值 {need}")
    if not noun_hit:
        reasons.append(f"商品标题不含品类名词（{'/'.join(split['aliases'])}）")
    return {
        "trend": trend_title,
        "item": item_title,
        "matched": matched,
        "noun": split["noun"],
        "aliases": list(split["aliases"]),
        "feature": split["feature"],
        "grams": split["grams"],
        "hit_grams": hit_grams,
        "miss_grams": miss_grams,
        "reasons": reasons,
    }


def match_trend_items(trend_title: str, items, mode: str = "strict", threshold: float = 0.7) -> list:
    """返回该趋势下标题对得上的商品（保持页面顺序）。"""
    split = split_trend_title(trend_title)
    matched = []
    for item in items or []:
        title = str(item.get("title") or item.get("label") or "")
        if trend_item_matches(split, title, mode, threshold):
            matched.append({"id": str(item.get("id") or item.get("item_id") or ""), "title": title[:80]})
    return matched


def pick_precise(items: list, *, limit: int, per_trend: int) -> list:
    """逐轮分配，每轮先处理最高分；若前一件已被占用，按候补分数重新排序。"""
    used, picked = set(), []
    for round_index in range(per_trend):
        waiting = [t for t in items if round_index < t.get("cap", per_trend)]
        before = len(picked)
        while waiting and len(picked) < limit:
            options = []
            for index, trend in enumerate(waiting):
                candidate = next((row for row in trend["matched"] if row["id"] not in used), None)
                if candidate:
                    options.append((-candidate.get("score", 0), -int(trend.get("labels") or 0),
                                    int(trend.get("index") or 0), index, candidate))
            if not options:
                break
            _, _, _, index, candidate = min(options)
            trend = waiting.pop(index)
            used.add(candidate["id"])
            picked.append({"key": trend["key"], "label": trend.get("label") or trend["key"],
                           "item_id": candidate["id"], "item_title": candidate["title"]})
        if len(picked) == before or len(picked) >= limit:
            break
    return picked



def _recent_publish(connection, shop_id, product_id, days):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    row = connection.execute(
        """SELECT COUNT(*) FROM publishes p JOIN tasks t ON t.id=p.task_id
        WHERE t.shop_id=? AND t.product_id=? AND p.created_at>=?
          AND p.status IN ('submitting','publishing','submitted','published')""",
        (shop_id, product_id, since)).fetchone()
    return int(row[0])


def apply(connection, task, caption, tags, *, title=""):
    """按模块校正文案/标签/关联商品，返回 (caption, tags, linked, problems)。"""
    module = task["module"]
    tags = list(dict.fromkeys(tags or []))
    linked = json.loads(task["product_ids"] or "[]") or [task["product_id"]]
    caption = (caption or "").strip()
    problems = []

    if module == "content":
        # 5.2：标题带核心关键词，限 15 字以内；必须添加内容标签；必须关联商品
        bare = re.split(r"[｜|]", caption)[0] if caption else ""
        short = variants.clean_title(bare or title or task["title"], TITLE_LIMIT)
        caption = short
        if not tags:
            tags = variants.tags_for(module, title or task["title"], task["position_type"],
                                     json.loads(task["variant_config"] or "{}"))
        if not tags:
            problems.append("内容中心必须带至少 1 个内容标签，否则没有话题流量")
        if not 1 <= len(linked) <= 6:
            problems.append("内容中心必须关联 1–6 个商品")
    elif module == "follow":
        # 5.3：只用订阅位；同一商品 7 天冷却（商品侧近似口径，买家维度频控由平台通道执行）
        if task["position_type"] != "subscription":
            problems.append("关注运营只使用订阅视频位置")
        days = int(db.get_setting(connection, "follow_cooldown_days", 7))
        if _recent_publish(connection, task["shop_id"], task["product_id"], days):
            problems.append(f"该商品 {days} 天内已有触达记录，关注运营会撞频控窗口")
    elif module == "soutui":
        # 5.1：微详情要求原创、非幻灯片式；这里至少要求文案与标签可用
        if not caption:
            problems.append("搜推素材需要一句可发布的文案")

    if module in const.BATCH_MODULES:
        problems.append("该模块不产出素材，请到对应页面批量提报/报名")

    return caption[:TITLE_LIMIT if module == "content" else 80], tags[:6], linked[:6], problems
