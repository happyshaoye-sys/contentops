"""内容中心文案生成：正文 / 内容标签（话题）/ 关联商品。

平台约束（光合「发布作品」页实测，2026-11-26 截图确认）：
- 正文编辑器：0/1000 字，**图文没有独立标题字段**，首句承担标题作用
- 「# 内容标签」是标签化输入（不是正文里手打 #），建议 3–5 个
- 「添加商品」商品选择器，必须挂 1–6 个
- 「创作者声明」必填：AI 生成的图要选「含AI生成内容」
- 图片最小 720×720，建议宽 ≥1440
"""

from __future__ import annotations

import re

BRAND_PREFIX = re.compile(r"^\s*(basic\s*house\s*/?\s*)?(百家好|BASIC\s*HOUSE)\s*", re.I)
MARKETING = re.compile(r"(爆款|爆品|包邮|清仓|秒杀|特价|限时|新品上市|官方正品|旗舰店)", re.I)

CATEGORY_WORDS = (
    "羽绒服", "羽绒外套", "棉服", "大衣", "风衣", "外套", "夹克", "卫衣", "毛衣", "针织衫", "开衫",
    "衬衫", "T恤", "马甲", "西装", "套装", "背心", "吊带", "连衣裙", "半身裙", "裙子", "牛仔裤",
    "阔腿裤", "直筒裤", "休闲裤", "运动裤", "长裤", "短裤", "围巾", "帽子", "包",
)
MATERIAL_WORDS = (
    "白鸭绒", "鸭绒", "鹅绒", "羽绒", "羊毛", "羊绒", "马海毛", "针织", "牛仔", "皮质", "皮草",
    "灯芯绒", "麻花", "混纺", "纯棉", "雪尼尔", "丝绒", "双面呢",
)
FIT_WORDS = ("宽松", "修身", "显瘦", "短款", "中长款", "长款", "廓形", "收腰", "直筒", "阔腿", "高腰", "慵懒")
DETAIL_WORDS = ("拼接", "撞色", "假两件", "连帽", "立领", "翻领", "菱格", "绗缝", "系带", "口袋", "拉链", "纽扣", "毛领")
STYLE_WORDS = ("复古", "极简", "法式", "通勤", "高级感", "韩版", "美式", "简约", "轻机能", "甜辣", "气质", "减龄")
SCENE_WORDS = ("通勤", "日常", "出游", "约会", "上课", "办公室", "逛街", "聚会", "旅行")

SCENE_LINES = {
    "通勤": "上下班穿也精神，坐一天不勒不皱",
    "日常": "日常随手一搭就好看，不用费心配色",
    "出游": "出门拍照很出片，风大也不怕",
    "约会": "约会穿显气色，拍照不用挑角度",
}

CTA_LINES = (
    "喜欢可以直接下单，尺码按平时穿就好",
    "评论区可以问我身高体重，帮你选码",
    "更多同色系搭配在主页，可以一起看",
)


def _clean(title: str) -> str:
    text = BRAND_PREFIX.sub("", title or "")
    text = MARKETING.sub("", text)
    text = re.sub(r"[|｜/、,，。;；:：!！?？\[\]【】()（）\"'“”]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _pick(words, text: str, limit: int = 2) -> list:
    found = [word for word in words if word in text]
    # 长词优先，避免「羽绒服」和「羽绒」同时命中
    found.sort(key=len, reverse=True)
    result = []
    for word in found:
        if any(word != other and word in other for other in result):
            continue
        result.append(word)
        if len(result) >= limit:
            break
    return result


def parse_product(title: str) -> dict:
    """把商品标题拆成 品类 / 材质 / 版型 / 细节 / 风格 / 场景。"""
    text = _clean(title)
    return {
        "clean": text,
        "category": (_pick(CATEGORY_WORDS, text, 1) or [""])[0],
        "materials": _pick(MATERIAL_WORDS, text, 2),
        "fits": _pick(FIT_WORDS, text, 2),
        "details": _pick(DETAIL_WORDS, text, 2),
        "styles": _pick(STYLE_WORDS, text, 2),
        "scenes": _pick(SCENE_WORDS, text, 1),
    }


def make_title(title: str, limit: int = 15) -> str:
    """≤15 字的标题（视频发布用；图文会作为正文首句）。"""
    info = parse_product(title)
    parts = []
    for group in (info["styles"], info["fits"], info["materials"], [info["category"]]):
        for word in group:
            if word and word not in parts:
                parts.append(word)
    text = "".join(parts) or info["clean"][:limit]
    if len(text) < 6 and info["details"]:
        text = "".join([info["details"][0], text])
    return text[:limit]


def make_topics(title: str, *, position: str = "guangguang", form: str = "image",
                extra: list | None = None) -> list:
    """内容标签（话题）：品类 + 风格 + 场景 + 形式词，3–5 个。"""
    info = parse_product(title)
    topics = []
    for word in [info["category"], *info["styles"], *info["fits"], info["materials"][0] if info["materials"] else ""]:
        if word and word not in topics:
            topics.append(word)
    base = ["穿搭", "好物分享"] if position == "guangguang" else ["单品分享"]
    if form == "image":
        base = ["图文种草", *base]
    for word in base:
        if word not in topics:
            topics.append(word)
    for word in (extra or []):
        if word and word not in topics:
            topics.append(word)
    return topics[:5]


def make_body(title: str, *, form: str = "image", position: str = "guangguang",
              extra_selling: list | None = None) -> str:
    """生成正文（≤1000 字）。首句 ≤15 字承担标题作用，后面分段讲卖点/场景/收尾。"""
    info = parse_product(title)
    head = make_title(title, 15)
    selling = []
    if info["materials"]:
        selling.append(f"{info['materials'][0]}用料，上身轻但保暖，不显蓬")
    if info["fits"]:
        selling.append(f"{'+'.join(info['fits'])}版型，遮肉又不拖沓，{info['category'] or '这件'}不挑身材")
    if info["details"]:
        selling.append(f"{'+'.join(info['details'])}细节，近看有层次，拍照很出片")
    selling.extend([item for item in (extra_selling or []) if item])
    if not selling:
        selling.append(f"{info['category'] or '这件'}细节处理干净，日常穿不挑搭配")

    scene_key = info["scenes"][0] if info["scenes"] else "日常"
    scene_line = SCENE_LINES.get(scene_key, "日常随手一搭就好看，不用费心配色")
    cta = CTA_LINES[sum(ord(char) for char in info["clean"]) % len(CTA_LINES)]

    lines = [head, "", "· ".join(selling)]
    lines.append(scene_line)
    if form == "video":
        lines.append("视频里能看到上身走动的效果，细节和垂感都拍清楚了")
    lines.append(cta)
    body = "\n".join(line for line in lines if line is not None)
    return body[:1000]


def compose(title: str, *, form: str = "image", position: str = "guangguang",
            linked: list | None = None, extra_selling: list | None = None,
            extra_topics: list | None = None) -> dict:
    """一次生成 标题 / 正文 / 话题 / 关联商品，供任务落库与人工编辑。"""
    return {
        "title": make_title(title),
        "caption": make_body(title, form=form, position=position, extra_selling=extra_selling),
        "tags": make_topics(title, position=position, form=form, extra=extra_topics),
        "product_ids": list(dict.fromkeys(linked or []))[:6],
    }


def validate(caption: str, tags: list, product_ids: list, *, form: str = "image") -> list:
    """按平台约束校验，返回问题清单（空表示可发布）。"""
    problems = []
    body = (caption or "").strip()
    if not body:
        problems.append("正文不能为空")
    elif len(body) > 1000:
        problems.append(f"正文超过 1000 字（当前 {len(body)} 字）")
    if form == "image":
        head = body.split("\n")[0] if body else ""
        if len(head) > 15:
            problems.append(f"正文首句 {len(head)} 字，建议 ≤15 字（图文没有独立标题，首句就是标题）")
    tags = [tag for tag in (tags or []) if str(tag).strip()]
    if not 1 <= len(tags) <= 6:
        problems.append(f"内容标签需 1–6 个（当前 {len(tags)} 个）")
    ids = [value for value in (product_ids or []) if value]
    if not 1 <= len(ids) <= 6:
        problems.append(f"关联商品需 1–6 个（当前 {len(ids)} 个）")
    return problems
