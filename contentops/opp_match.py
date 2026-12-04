"""商机 × 商品 匹配器：先判断能不能提报，再谈提报几条。

背景（2026-12-03 复盘）：提报逻辑原来是「拿商机名去商品库搜一次、取前 50 条全提报」，
于是商机「高领羊毛马甲」提报成了「米白色长袖T恤」、「羊绒长袖打底衫」和「毛领落肩大衣」
提报的是同一批商品，平台全判「未通过」——白烧额度（每天才 170 件）。

这里的规则（宁可少提，也别乱提）：

1. **商机分两类**
   - 品类型（名字里有具体品类，如「桶型牛仔裤」「高领羊毛马甲」）→ 可以按标题匹配；
   - 风格型（只有风格/情绪词，如「西部旷野风」「朋克诗意风」）→ 标题匹配无意义，
     只收进「待人工/待图像匹配」，不自动提报。
2. **硬条件（平台会判的）**：商品标题必须包含商机的**核心品类词**（同义词组算命中，
   如 毛衫≈毛衣≈针织衫；但 皮裤≠牛仔裤）；
3. **加权条件**：版型词（高领/阔腿/连帽…）、材质词（羊毛/牛仔/羽绒…）、颜色词（正红/无花果色…）；
4. **排除词**：商机的强材质/品类与商品冲突时直接出局（皮裤 撞 牛仔/卫裤 等）；
5. 输出分数 + 理由，`score >= 阈值` 才建议提报；中间分进「待确认」。

用法见 `tools/opp_preflight.py`。
"""

from __future__ import annotations

import re

# ---- 词表（女装为主，按需扩充）-------------------------------------------------
CATEGORY_WORDS = [
    "羽绒马甲", "羽绒服", "马甲", "大衣", "呢大衣", "风衣", "棉服", "夹克", "西装",
    "连衣裙", "半身裙", "背带裙", "短裙", "长裙", "旗袍", "套装", "睡衣",
    "牛仔裤", "阔腿裤", "直筒裤", "九分裤", "七分裤", "短裤", "皮裤", "卫裤",
    "休闲裤", "打底裤", "长裤", "半身", "裤",
    "开衫", "毛衣", "毛衫", "针织衫", "卫衣", "t恤", "T恤", "恤", "衬衫", "打底衫",
    "上衣", "外套",
]
# 同义词/等价组：同一组里任意两个互认
SYNONYM_GROUPS = [
    {"毛衫", "毛衣", "针织衫", "针织开衫", "毛线衣"},
    {"开衫", "针织开衫"},
    {"t恤", "恤", "打底衫"},
    {"大衣", "呢大衣", "毛呢外套"},
    {"羽绒服", "羽绒衣", "羽绒"},
    {"长裤", "休闲裤", "直筒裤", "阔腿裤", "卫裤"},
]
# 强冲突：商机有 A 时，商品出现 B（同组）就出局
CONFLICTS = [
    ({"皮裤"}, {"牛仔", "卫裤", "雪纺", "针织"}),
    ({"牛仔"}, {"皮裤", "雪纺", "针织"}),
    ({"羽绒服"}, {"针织", "雪纺", "牛仔"}),
    ({"连衣裙", "半身裙", "裙"}, {"裤", "T恤", "毛衣", "大衣"}),
    ({"裤"}, {"裙", "连衣裙", "上衣", "衬衫"}),
    ({"马甲"}, {"连衣裙", "裤"}),
    ({"大衣"}, {"T恤", "卫衣", "打底衫"}),
]

SHAPE_WORDS = ["高领", "半高领", "低领", "v领", "V领", "圆领", "立领", "翻领", "连帽",
               "落肩", "插肩", "泡泡袖", "长袖", "短袖", "无袖", "吊带", "露肩",
               "阔腿", "直筒", "宽松", "修身", "收腰", "a字", "A字", "短款", "长款",
               "假两件", "拼接", "开衩", "褶皱", "七分", "九分", "五分", "中长款"]
MATERIAL_WORDS = ["羊毛", "羊绒", "羊毛混纺", "针织", "毛线", "毛呢", "呢", "棉", "加绒",
                  "羽绒", "白鸭绒", "鸭绒", "牛仔", "皮", "pu", "PU", "雪纺", "真丝",
                  "蕾丝", "提花", "斜纹", "灯芯绒", "法兰绒", "摇粒绒", "莱赛尔", "莫代尔"]
COLOR_WORDS = ["正红", "酒红", "红", "无花果色", "米白", "米色", "白", "黑", "深蓝", "蓝",
               "牛仔蓝", "浅蓝", "驼", "卡其", "灰", "咖", "棕", "绿", "粉", "紫", "杏", "银"]

STYLE_ONLY_HINTS = ["风", "系", "感", "氛围", "艺术", "诗意", "旷野", "复古", "松弛", "法式"]

# 风格词 → 商品标题里应该出现的词（用于「风格型商机」给待确认候选，不自动提报）
# 一行 = (商机名里的触发词, 期望商品标题里出现的词, 人话标签)
STYLE_TAGS = [
    (("针织", "毛衣", "毛织", "绒"), ("针织", "毛衣", "毛衫", "毛线", "羊毛", "羊绒"), "针织毛织"),
    (("极简", "cleanfit", "简约", "淡人", "知识分子", "书呆子"),
     ("简约", "纯色", "基础", "百搭", "衬衫", "西装"), "极简基础"),
    (("复古", "老钱", "新贵", "摩登", "高智", "智识"),
     ("复古", "格纹", "灯芯绒", "西装", "衬衫", "驼", "卡其", "棕"), "复古老钱"),
    (("叠穿", "多层次", "洋葱", "拼接"),
     ("马甲", "背心", "开衫", "两件", "拼接", "撞色", "卫衣"), "叠穿拼接"),
    (("朋克", "甜辣", "硬朗", "辣妹"),
     ("皮", "黑", "铆钉", "拉链", "短款", "紧身"), "朋克硬朗"),
    (("芭蕾", "柔光", "浪漫", "极繁", "绮梦", "田园", "甜"),
     ("蕾丝", "雪纺", "碎花", "印花", "粉", "收腰", "裙"), "柔美浪漫"),
    (("运动", "机能", "轻未来"),
     ("卫衣", "运动", "灰", "尼龙", "冲锋", "宽松"), "运动机能"),
    (("野趣", "奢享", "西部", "旷野"),
     ("麂皮", "皮", "棕", "卡其", "做旧", "牛仔"), "野趣质感"),
    (("斯拉夫", "抗冻", "入冬", "保暖", "实穿", "温绒"),
     ("羊毛", "羊绒", "羽绒", "毛领", "加厚", "加绒", "保暖"), "保暖厚实"),
    (("忧郁", "文艺", "诗意", "原生"),
     ("灰", "米", "棉", "宽松", "简约", "针织"), "文艺清冷"),
    (("中式", "国风", "东方"),
     ("立领", "盘扣", "真丝", "中式", "提花"), "中式"),
    (("冷都", "都市", "办公室", "海妖"),
     ("黑", "西装", "大衣", "简约", "挺括", "修长"), "都市通勤"),
]

HIGH_THRESHOLD = 60
MID_THRESHOLD = 35


def _hits(text: str, words) -> list[str]:
    lowered = text.lower()
    found = []
    for word in words:
        if word.lower() in lowered:
            found.append(word)
    return found


def _same_family(left: str, right: str) -> bool:
    if left == right:
        return True
    for group in SYNONYM_GROUPS:
        if left in group and right in group:
            return True
    return False


def core_category(text: str) -> str:
    """从标题里取最具体的品类词（先长后短）。"""
    lowered = str(text or "").lower()
    best = ""
    for word in CATEGORY_WORDS:
        if word.lower() in lowered and len(word) > len(best):
            best = word
    return best


def parse_opportunity(name: str) -> dict:
    """把商机名拆成：核心品类 / 版型 / 材质 / 颜色 + 匹配模式。

    mode：
      - `category`：有品类核心词（桶型牛仔裤、高领羊毛马甲…）→ 按品类硬匹配；
      - `material`：没品类但指定了材质（灯芯绒复兴…）→ 要求标题带该材质；
      - `style`：只有风格词（西部旷野风、多层次穿搭…）→ 标题匹配无意义，只能给"待确认候选"；
      - `invalid`：根本不是商机（有些台账行里是纯商品 ID）。
    """
    text = str(name or "").strip()
    if not text:
        return {"name": text, "core": "", "attrs": [], "materials": [], "style_only": True,
                "mode": "invalid"}
    if re.fullmatch(r"\d{8,}", text):
        return {"name": text, "core": "", "attrs": [], "materials": [], "style_only": True,
                "mode": "invalid"}
    core = core_category(text)
    materials = _hits(text, MATERIAL_WORDS)
    attrs = set(_hits(text, SHAPE_WORDS)) | set(materials) | set(_hits(text, COLOR_WORDS))
    if core:
        mode = "category"
    elif materials:
        mode = "material"
    else:
        mode = "style"
    return {"name": text, "core": core, "attrs": sorted(attrs), "materials": sorted(materials),
            "style_only": mode == "style", "mode": mode}


def style_profile(name: str) -> list[dict]:
    """风格型商机 → 它大概想要什么（触发词命中哪些行）。"""
    text = str(name or "")
    hits = []
    for triggers, want, label in STYLE_TAGS:
        if any(trigger in text for trigger in triggers):
            hits.append({"label": label, "want": list(want),
                         "trigger": next(trigger for trigger in triggers if trigger in text)})
    return hits


def suggest_style(name: str, products: list[dict], limit: int = 5) -> list[dict]:
    """风格型商机的**待确认候选**（只排序，不自动提报）。

    打分很朴素：命中的风格要求词越多越靠前；至少要命中 2 个词才算候选。
    """
    profile = style_profile(name)
    if not profile:
        return []
    wanted = [word for row in profile for word in row["want"]]
    scored = []
    for product in products:
        title = str(product.get("title") or "")
        hits = [word for word in wanted if word.lower() in title.lower()]
        if len(hits) < 2:
            continue
        scored.append({**product, "score": min(100, 30 + 20 * len(hits)), "hits": hits,
                       "reason": "；".join(row["label"] for row in profile
                                           if any(word.lower() in title.lower() for word in row["want"]))})
    scored.sort(key=lambda row: (-row["score"], -len(row["hits"])))
    return scored[:limit]


def score(opportunity: dict, product_title: str) -> dict:
    """给「商机 × 商品」打分。返回 {score, ok, reasons, blocks}。"""
    title = str(product_title or "")
    mode = opportunity.get("mode") or ("category" if opportunity.get("core") else "style")
    if mode == "invalid":
        return {"score": 0, "ok": False, "reasons": [],
                "blocks": ["台账里这条不是商机（看起来是商品 ID）"]}
    if mode == "style":
        return {"score": 0, "ok": False, "reasons": [],
                "blocks": ["商机只有风格词，没有品类/材质词，标题匹配无意义"
                           "（用 suggest_style 出「待确认候选」，人工点）"]}
    if mode == "material":
        wanted = opportunity.get("materials") or []
        hits = [word for word in wanted if word.lower() in title.lower()]
        if not hits:
            return {"score": 0, "ok": False, "reasons": [],
                    "blocks": [f"商品标题没有商机指定的材质（{'/'.join(wanted) or '-'}）"]}
        points = min(100, 50 + 15 * len(hits))
        return {"score": points, "ok": points >= HIGH_THRESHOLD,
                "reasons": [f"命中材质「{'、'.join(hits)}」"], "blocks": []}
    reasons: list[str] = []
    blocks: list[str] = []
    core = str(opportunity.get("core") or "")
    product_core = core_category(title)
    if not core:
        return {"score": 0, "ok": False, "reasons": [], "blocks": ["商机名里没解析出品类词"]}
    # 硬条件 1：品类一致
    if not product_core:
        blocks.append(f"商品标题里没有品类词（商机核心是「{core}」）")
    elif not _same_family(core, product_core):
        blocks.append(f"品类不一致：商机「{core}」 vs 商品「{product_core}」")
    # 硬条件 2：强冲突
    for need, avoid in CONFLICTS:
        if any(word in core for word in need) and any(word in title for word in avoid):
            blocks.append(f"冲突词：商机「{core}」不该出现「{'/'.join(avoid)}」")
            break
    points = 0
    if not blocks:
        points += 50
        reasons.append(f"品类命中「{core}」")
        for attr in opportunity.get("attrs") or []:
            if attr.lower() in title.lower():
                points += 12
                reasons.append(f"命中条件「{attr}」")
            elif attr in SHAPE_WORDS:
                points -= 6
                reasons.append(f"缺版型「{attr}」")
            elif attr in MATERIAL_WORDS:
                points -= 10
                reasons.append(f"缺材质「{attr}」")
            elif attr in COLOR_WORDS:
                points -= 4
                reasons.append(f"缺颜色「{attr}」")
    points = max(0, min(100, points))
    return {"score": points, "ok": points >= HIGH_THRESHOLD, "reasons": reasons,
            "blocks": blocks}


def rank(opportunity: dict, products: list[dict], limit: int = 3) -> dict:
    """给一个商机挑最该提报的商品。

    products: [{id, title}, ...]
    返回 {auto: [...], review: [...], rejected: n, style_only: bool, why: str}
    """
    scored = []
    for product in products:
        result = score(opportunity, product.get("title") or "")
        scored.append({**product, **result})
    auto = [row for row in scored if row["ok"]]
    review = [row for row in scored
              if not row["ok"] and row["score"] >= MID_THRESHOLD and not row["blocks"]]
    auto.sort(key=lambda row: row["score"], reverse=True)
    review.sort(key=lambda row: row["score"], reverse=True)
    return {"auto": auto[:limit], "review": review[:limit * 2],
            "rejected": len(scored) - len(auto) - len(review),
            "style_only": bool(opportunity.get("style_only")),
            "why": "" if not opportunity.get("style_only")
            else "商机只有风格词，建议走图像相似度或人工挑选"}
