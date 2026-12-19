"""本地文案生成器：替代素材大师的 `/api/search-material/copy`。

素材大师的文案口径（实测 3 条变体反推）：
  title  15~17 字：情绪钩子 + 品类，常见「秋冬自带松弛感！复古翻领毛衣开衫」
  body   4 句 ~20 字/句，依次是：①材质质感 ②领型/门襟细节 ③版型与显瘦 ④搭配场景收束
  topics 4 个 # 标签：风格 / 单品 / 场景 / 季节

本实现：词库 + 句式模板 + 组合去重，句数与标签数与它一致。
2026-12-15 改：标题从商品标题里取卖点词（费尔岛 / 提花 / 撞色……）+ 面料 + 具体品类（短外套 / 夹克……），
硬限 20 字（搜推标题上限，超了会被截断在半个词上）；第二句不再出现「门襟与走线」这类拼出来的怪句。
面料只用商品标题里有的词（「仿××」保留「仿」），发布前还有 copy_guard 兜底。
对外入口：write(profile, scenes, count) -> [{"title","body","topics"}]
"""

from __future__ import annotations

import random
from typing import Iterable

# 2026-12-19 运营反馈「文案太 low」：把「氛围感拉满 / 一眼心动 / 穿到哭」这类堆词钩子换成
# 说人话、能对上商品细节的说法（版型、领口、厚度、叠穿），标题仍受 20 字上限约束。
HOOKS = (
    "宽松版型不压个子", "领口利落不松垮", "厚度刚好不臃肿", "叠穿一件也不挤",
    "上身就是直筒轮廓", "肩线很稳不塌", "下摆不鼓包", "袖长刚好盖过手腕",
    "面料有点分量但不沉", "配色耐看不挑人",
)
HOOKS_BY_SEASON = {
    "秋冬": ("厚度刚好，深秋到初冬都能穿", "叠穿一件也不显臃肿", "宽松版型，上身不压个子"),
    "春夏": ("薄薄一件，透气得刚好", "上身清爽，不闷不黏", "袖长利落，抬手不勒"),
}

MATERIAL_LINES = (
    "{material}摸起来细腻，上身不扎皮肤，",
    "蓬松度和厚度都在，{material}质感不廉价，",
    "{material}贴身也不闷，透气性还可以，",
    "细看有层次的花纱肌理，{material}透气又保暖，",
)

# ------------------------------------------------ 第一句（材质/手感）按品类族写
# 2026-12-15：以前标题认不出面料就默认「针织」，而且第一句全是毛衣口吻（不扎/花纱/不闷不痒），
# 羽绒服、棉服、卫衣、衬衫、裤子都被写成针织，约 195 篇（已发光合 11、搜推 136）。
# 面料只在文案这里另行识别，不改 scene_planner：它的画像也进出图 prompt。
# (标题关键词, 文案里的叫法) —— 越靠前优先级越高
COPY_MATERIALS = (
    ("白鹅绒", "白鹅绒"), ("鹅绒", "鹅绒"), ("白鸭绒", "白鸭绒"), ("鸭绒", "鸭绒"), ("羽绒", "羽绒"),
    # 「仿××」由 copy_material 统一补「仿」：标题写的是真羊羔毛就不能写成仿的，反过来更不行
    ("羊羔毛", "羊羔毛"), ("羊羔绒", "羊羔绒"), ("羊绒", "羊绒"), ("羊毛", "羊毛"),
    ("毛呢", "毛呢"), ("呢子", "呢子"), ("德绒", "德绒"), ("摇粒绒", "摇粒绒"), ("加绒", "加绒"),
    ("抓绒", "抓绒"), ("兔毛", "兔毛"), ("麂皮", "麂皮"), ("天鹅绒", "天鹅绒"),
    ("毛茸茸", "毛绒"), ("毛绒", "毛绒"),
    ("莱赛尔", "莱赛尔"), ("灯芯绒", "灯芯绒"), ("真丝", "真丝"), ("雪纺", "雪纺"), ("亚麻", "亚麻"),
    ("牛仔", "牛仔"), ("皮革", "皮革"), ("花纱", "花纱针织"), ("针织", "针织"), ("毛线", "针织"),
    ("纯棉", "纯棉"),
)
DOWN_MATERIALS = ("白鹅绒", "鹅绒", "白鸭绒", "鸭绒", "羽绒")
KNIT_CATEGORIES = ("针织开衫", "开衫", "毛衣", "羊毛衫", "针织衫")
BOTTOM_CATEGORIES = ("长裤", "半身裙")

# 族 → (有面料名的句子, 没有面料名的句子)
FAMILY_LINES = {
    "down": (("{material}填充蓬松轻盈，穿上像裹了团云，", "上身很轻，{material}一捏就回弹，",
              "保暖但不笨重，{material}锁温很在线，"),
             ("填充蓬松轻盈，穿上像裹了团云，", "上身很轻，保暖却一点不笨重，")),
    "padded": (("填充厚实不压身，挡风保暖很够用，", "做得一点不臃肿，蓬松度刚刚好，"),
               ("填充厚实不压身，挡风保暖很够用，", "做得一点不臃肿，蓬松度刚刚好，")),
    "wool": (("{material}呢面细腻有垂感，上身很有分量，", "{material}的质地挺括顺滑，一摸就知道不廉价，"),
             ("呢面细腻有垂感，上身很有分量，", "质地挺括顺滑，一摸就知道不廉价，")),
    # 标题里没有「呢」的羊毛/羊绒外套（夹克、抓绒拼接等）：不写呢面
    "wool_plain": (("{material}手感细腻，保暖又不显厚重，", "{material}的质感很温润，上身很有分量，"),
                   ("手感细腻，保暖又不显厚重，",)),
    "soft": (("{material}面料软软的很亲肤，贴身穿也不闷，", "摸起来软乎乎的，{material}穿着暖和不扎，"),
             ("面料软软的很亲肤，贴身穿也不闷，", "手感比想象中好，穿一天也舒服，")),
    "drape": (("{material}面料垂感好，上身清爽不贴身，", "{material}摸着顺滑，垂坠感很自然，"),
              ("面料垂感好，走起来很飘逸，", "垂坠感很自然，上身清爽不闷，")),
    "crisp": (("{material}面料挺括有型，上身很利落，", "{material}摸着清爽透气，不容易起皱，"),
              ("面料挺括有型，洗了也不容易皱，", "面料清爽透气，上身很利落，")),
    "generic": (("{material}面料手感很好，上身舒服不闷，", "质感在线的{material}，上手就觉得不廉价，"),
                ("面料手感比想象中好，上身舒服不闷，", "上手就觉得不廉价，做工很扎实，")),
}

# 下装：没有领口/肩线，搭配写上装
BOTTOM_DETAIL_LINES = (
    "腰头和{detail}都做得很利落，整条不显单调。",
    "细节用{detail}收得很干净，基础款里少见的精致感。",
    "很耐看的{detail}设计，凑近看才知道质感好在哪。",
)
BOTTOM_FIT_LINES = (
    "{fit}包容度很好，胯宽也能穿，{effect}。",
    "{fit}上身不紧绷，{effect}，坐着也不勒。",
    "{fit}藏肉又显高，{effect}，走路很舒服。",
)
BOTTOM_PLAIN_LINES = (
    "腰头做得很利落，整条不显单调。",
    "走线细密平整，凑近看也经得起挑剔。",
    "做工收得很干净，基础款里少见的精致感。",
)
BOTTOM_EFFECTS = ("腿型看着更直", "显高显腿长", "遮住胯宽", "比例看着更挺", "遮住小肚腩")
TOPS = ("短款针织开衫", "白色衬衫", "宽松卫衣", "修身打底衫", "短款羽绒服", "西装外套")
# 连衣裙：搭配写外套（按季节分）
OUTERS = ("短款针织开衫", "牛仔外套", "西装外套", "短款羽绒服", "长款大衣")
SUMMER_OUTERS = ("薄款针织开衫", "牛仔外套", "防晒衬衫", "小西装")


FAKE_PREFIXES = ("人造", "仿")


def copy_material(profile: dict) -> str:
    """文案用的面料名：先查 COPY_MATERIALS；「棉」要排除 棉服/棉衣/棉袄 里的棉。认不出返回空串。

    商品标题写「仿××」「人造××」时原样带上前缀。
    """
    title = str(profile.get("title") or "")
    for key, name in COPY_MATERIALS:
        position = title.find(key)
        if position < 0:
            continue
        for prefix in FAKE_PREFIXES:
            if title[max(0, position - len(prefix)):position] == prefix:
                return prefix + name
        return name
    if "棉" in title.replace("棉服", "").replace("棉衣", "").replace("棉袄", ""):
        return "棉质"
    if not title:
        # 没有标题时才信画像（画像的「棉质」可能来自「棉服」，这里也排掉）
        material = str(profile.get("material_zh") or "")
        return "" if material == "棉质" else material
    return ""


def material_family(profile: dict, material: str) -> str:
    category = str(profile.get("category_zh") or "")
    title = str(profile.get("title") or "")
    if material in DOWN_MATERIALS or category == "羽绒服":
        return "down"
    if category == "棉服" or any(key in title for key in ("棉服", "棉衣", "棉袄")):
        return "padded"
    if material == "毛呢" or (category == "大衣" and "呢" in title):
        return "wool"
    if category == "大衣":
        return "wool_plain" if material in ("羊毛", "羊绒") else "generic"
    if category in KNIT_CATEGORIES or material in ("针织", "花纱针织"):
        return "knit"
    if category in ("卫衣", "T恤") or material.lstrip("仿").replace("人造", "") in (
            "加绒", "德绒", "羊羔毛", "羊羔绒", "摇粒绒", "抓绒", "兔毛", "毛绒", "麂皮", "天鹅绒"):
        return "soft"
    if material in ("羊毛", "羊绒"):
        if "呢" in title:
            return "wool"
        return "wool_plain" if any(key in title for key in ("大衣", "外套", "夹克")) else "knit"
    if category in ("衬衫", "连衣裙", "半身裙", "长裤") or material in (
            "莱赛尔", "亚麻", "真丝", "雪纺", "棉质", "纯棉", "牛仔", "灯芯绒"):
        if "垂" in title or (category in ("连衣裙", "半身裙") and "挺" not in title):
            return "drape"
        return "crisp"
    return "generic"


def material_line(rng: random.Random, profile: dict, material: str) -> str:
    family = material_family(profile, material)
    if family == "knit":
        material = material or "针织"   # 针织族本来就是针织，沿用原来的句子
        bank = MATERIAL_LINES if material == "花纱针织" else MATERIAL_LINES[:3]
    else:
        with_name, without_name = FAMILY_LINES[family]
        bank = with_name if material else without_name
    return _pick(rng, bank).format(material=material)
# ------------------------------------------------ 卖点词：从商品标题里原样取，放进标题和第二句
# (标题里的写法, 文案里的叫法)；越靠前越优先，标题最多放 2 个
SELLING_POINTS = (
    ("费尔岛", "费尔岛"), ("小香风", "小香风"), ("提花", "提花"), ("绞花", "绞花"), ("麻花", "麻花纹"),
    ("刺绣", "刺绣"), ("贴布", "贴布"), ("流苏", "流苏"), ("毛边", "毛边"), ("亮片", "亮片"),
    ("千鸟格", "千鸟格"), ("菱格", "菱格"), ("格纹", "格纹"), ("条纹", "条纹"), ("波点", "波点"),
    ("撞色", "撞色"), ("双面穿", "双面穿"), ("假两件", "假两件"), ("毛领", "毛领"), ("大翻领", "大翻领"),
    ("牛角扣", "牛角扣"), ("盘扣", "盘扣"), ("印花", "印花"), ("拼接", "拼接"), ("绗缝", "绗缝"),
    ("美拉德", "美拉德"), ("巴恩风", "巴恩风"), ("机车", "机车"), ("工装", "工装"),
)
# 互相重复的卖点：有前者就不再要后者
POINT_SHADOWS = {"费尔岛": ("提花",), "千鸟格": ("格纹",), "菱格": ("格纹", "绗缝"), "大翻领": ("毛领",)}
# 具体品类（标题里怎么写就怎么用）：取在商品标题里最先出现的那个；外套/上衣这类泛称只在没有具体品类时用
TITLE_CATEGORIES = (
    "短外套", "夹克", "派克服", "羽绒服", "羽绒马甲", "棉服", "棉衣", "大衣", "风衣", "西装", "马甲", "马夹",
    "背心", "针织开衫", "开衫", "毛衣", "羊毛衫", "针织衫", "卫衣", "衬衫", "连衣裙", "半身裙", "半裙",
    "西装裤", "阔腿裤", "弯刀裤", "直筒裤", "牛仔裤", "休闲裤", "打底裤", "卫裤", "长裤", "A字裙", "衬衫裙",
    "套装", "T恤", "打底衫",
)
GENERIC_CATEGORIES = ("外套", "上衣")
KNIT_TITLE_CATEGORIES = ("针织开衫", "开衫", "毛衣", "羊毛衫", "针织衫")
STYLE_POINTS = ("美拉德", "巴恩风", "机车", "工装")
CATEGORY_ALIAS = {"马夹": "马甲", "半裙": "半身裙", "棉衣": "棉服"}
TITLE_LIMIT = 20          # 搜推标题上限；光合 30，按小的来
TITLE_SHAPES = (
    "{core}｜{hook}",
    "{hook}！{core}",
    "这件{core}{tail}",
    "{core}，{hook}",
)
TITLE_TAILS = ("很好穿", "版型正", "细节耐看", "不臃肿", "不挑人")
SHORT_HOOKS = ("版型很正", "厚度刚好", "叠穿不挤", "领口利落", "不挑人", "袖长合适")
SHORT_HOOKS_SUMMER = ("薄款不闷", "版型很正", "透气清爽", "不挑人", "袖长合适")

# 第二句（细节）：有卖点写卖点；没有就别硬拼「门襟与走线」
POINT_LINES = (
    "{point}是这件的灵魂，近看细节很耐看。",
    "最喜欢{point}这个细节，基础款里少见的巧思。",
    "{point}一上身就很出彩，不容易和别人撞衫。",
    "{point}的设计很有记忆点，随手一穿就不单调。",
)
POINT_COLLAR_LINES = (
    "{collar}加上{point}，这一处的层次就出来了。",
    "{collar}很修饰脸型，{point}又让它不像基础款。",
    "{collar}收得住，{point}也做得克制，整体不花哨。",
)
PLAIN_DETAIL_LINES = (
    "走线细密平整，凑近看也经得起挑剔。",
    "版型和做工都扎实，翻过来看内里也整齐。",
    "接缝处理得干净，没有多余线头。",
    "肩缝和下摆都收得平整，不硌人。",
)
PLAIN_COLLAR_LINES = (
    "{collar}把颈线修饰得很干净，整件利落不拖沓。",
    "很喜欢的{collar}设计，上身显得精神又利落。",
    "{collar}开得刚刚好，配什么都不突兀。",
)
GENERIC_DETAILS = ("门襟与走线", "门襟细节", "")


def selling_points(title: str, limit: int = 3) -> list[str]:
    """商品标题里的卖点词，按 SELLING_POINTS 的优先级排，去掉互相重复的。"""
    text = str(title or "")
    found = [name for key, name in SELLING_POINTS if key in text]
    shadowed = {low for high in found for low in POINT_SHADOWS.get(high, ())}
    return [name for name in found if name not in shadowed][:limit]


def title_category(profile: dict) -> str:
    """标题用的具体品类：商品标题里最先出现的具体品类词；没有就退回泛称 / 画像品类。"""
    text = str(profile.get("title") or "")
    # 「衬衫领」「西装领」说的是领型，不是品类
    hits = [(text.find(word), -len(word), word) for word in TITLE_CATEGORIES
            if word in text and text[text.find(word) + len(word):][:1] != "领"]
    if hits:
        word = min(hits)[2]
        return CATEGORY_ALIAS.get(word, word)
    for word in GENERIC_CATEGORIES:
        if word in text:
            return word
    category = str(profile.get("category_zh") or "")
    return "" if category in ("", "单品") else category


def _core(points: list[str], material: str, category: str, style: str, budget: int) -> str:
    """卖点 + 面料 + 品类，按长度预算逐步删减（先删第二个卖点，再删面料，再删第一个卖点）。"""
    if material and category and (material in category or (
            material in ("针织", "花纱针织") and category in KNIT_TITLE_CATEGORIES)):
        material = ""                      # 「羽绒」+「羽绒服」、「针织」+「毛衣」不重复
    # 风格类卖点（美拉德 / 工装……）只在没有工艺和花型卖点时才进标题
    craft = [point for point in points if point not in STYLE_POINTS]
    points = craft or points
    options = [
        "".join(points[:2]) + material + category,
        "".join(points[:1]) + material + category,
        "".join(points[:2]) + category,
        "".join(points[:1]) + category,
        material + category,
        (style if style and not points else "") + category,
        category,
    ]
    for option in options:
        if option and len(option) <= budget:
            return option
    return category[:budget]


def compose_title(rng: random.Random, profile: dict, material: str, hook_pool: list[str],
                  index: int, style: str = "", base: int = 0) -> str:
    """拼标题：保证 ≤ TITLE_LIMIT，商品没有品类时退回老句式。"""
    category = title_category(profile)
    if not category:
        return ""
    points = selling_points(profile.get("title") or "")
    # 同一商品的几条变体按 index 轮换钩子和句式（base 每个商品随机一次），不会两条撞同一个钩子
    shape = TITLE_SHAPES[(base + index) % len(TITLE_SHAPES)]
    hook = hook_pool[(base + index) % len(hook_pool)]
    tail = _pick(rng, TITLE_TAILS)
    fixed = len(shape.replace("{core}", "").replace("{hook}", hook).replace("{tail}", tail))
    core = _core(points, material, category, style, TITLE_LIMIT - fixed)
    title = shape.format(core=core, hook=hook, tail=tail)
    return title if len(title) <= TITLE_LIMIT else core[:TITLE_LIMIT]


def detail_line(rng: random.Random, profile: dict, collar: str, has_collar: bool, detail: str) -> str:
    points = [point for point in selling_points(profile.get("title") or "")
              if point not in STYLE_POINTS]      # 风格词不当「细节」写
    if points:
        point = points[0]
        if has_collar and rng.random() < 0.5:
            return _pick(rng, POINT_COLLAR_LINES).format(collar=collar, point=point)
        return _pick(rng, POINT_LINES).format(point=point)
    if detail not in GENERIC_DETAILS:
        bank = DETAIL_LINES if has_collar else DETAIL_LINES_NO_COLLAR
        return _pick(rng, bank).format(collar=collar, detail=detail)
    if has_collar:
        return _pick(rng, PLAIN_COLLAR_LINES).format(collar=collar)
    return _pick(rng, PLAIN_DETAIL_LINES)


DETAIL_LINES = (
    "{collar}把颈线修饰得很干净，{detail}利落不拖沓。",
    "{collar}搭配{detail}，基础款里少见的精致感。",
    "很喜欢的{collar}设计，配{detail}整件都不显单调。",
    "{collar}开得刚刚好，{detail}也做得干净，远看近看都立得住。",
    "{collar}这一处最见心思，配合{detail}，穿起来一点不呆板。",
    "{detail}走线整齐，{collar}收得利落，不用刻意打扮也体面。",
)
# 标题/画像里没抓到他领型时的兜底句（别硬塞「小常规」这类怪词）
DETAIL_LINES_NO_COLLAR = (
    "细节用{detail}收得很干净，基础款里少见的精致感。",
    "{detail}做得很利落，整件不显单调。",
    "很耐看的{detail}设计，凑近看才知道质感好在哪。",
    "做工和{detail}都处理得干净，翻过来看内里也整齐。",
    "{detail}这一处最容易偷工，这件反而做得挺讲究。",
    "{detail}收得干脆，衣摆在身上是服帖的那种。",
)
FIT_LINES = (
    "{fit}包容度很好，微胖也能穿，{effect}。",
    "{fit}上身不臃肿，{effect}，坐着也不勒。",
    "肩线做得很稳，{fit}自然垂坠，{effect}。",
    "{fit}藏肉又不绷，抬手的动作也不受限，{effect}。",
    "{fit}的余量给得刚好，里面加一件也不挤，{effect}。",
    "一上身就是{fit}的轮廓，不堆料，{effect}。",
)
EFFECTS = ("显瘦一圈", "比例看着更挺", "遮住小肚腩", "腰线自然就出来了", "视觉上瘦了半码",
           "侧面看着很利落", "下摆不鼓包")
SCENE_LINES = (
    "配{lower}就是{style}那味，通勤约会都撑得住。",
    "搭{lower}再踩双短靴，{style}氛围感直接拉满。",
    "日常出门配{lower}，{style}又不刻意。",
    "换成{lower}也能穿，{style}一套就出门。",
    "上半身清爽点，配{lower}就很{style}。",
    "配{lower}站一会儿就能拍，{style}这块没跑。",
)
# 春夏款不踩短靴；条数、顺序与 SCENE_LINES 对齐，随机序列不变
SUMMER_SCENE_LINES = (
    "配{lower}就是{style}那味，通勤约会都撑得住。",
    "搭{lower}再踩双小白鞋，{style}氛围感直接拉满。",
    "日常出门配{lower}，{style}又不刻意。",
    "换成{lower}也能穿，{style}一套就出门。",
    "上半身清爽点，配{lower}就很{style}。",
    "配{lower}站一会儿就能拍，{style}这块没跑。",
)
LOWERS = ("深色半身裙", "阔腿牛仔裤", "直筒西裤", "百褶裙", "黑色打底裤", "亚麻长裤")
SEASON_TAGS = ("#秋冬穿搭", "#秋日穿搭", "#入冬搭配", "#换季穿搭")
SUMMER_TAGS = ("#春夏穿搭", "#夏日穿搭", "#换季穿搭")

TITLE_PATTERNS = (
    "{style}{category}｜{hook}",
    "{style}{category}，{hook}",
    "{hook}，{style}{category}",
    "{style}{category}：{hook}",
)
# 画像里没有品类时（标题抓不到），用不带品类的句式，避免出现「简约单品」这种怪词
TITLE_PATTERNS_NO_CAT = (
    "{hook}，细节比想的经得住看",
    "{hook}，上身比想的还合身",
    "{hook}，秋冬出门就穿它",
    "{hook}，随手一穿就立住了",
)
# 春夏款兜底标题：不写「秋冬」；条数与 TITLE_PATTERNS_NO_CAT 对齐
TITLE_PATTERNS_NO_CAT_SUMMER = (
    "{hook}，细节比想的经得住看",
    "{hook}，上身比想的还合身",
    "{hook}，这个夏天就穿它",
    "{hook}，随手一穿就立住了",
)
# 通用钩子里带秋冬口吻的，春夏款不用
AUTUMN_HOOKS = ("秋冬自带松弛感", "秋日衣橱必备", "一眼心动的软糯感", "软乎乎的质感谁懂")


def _pick(rng: random.Random, table: Iterable[str]) -> str:
    table = list(table)
    return table[rng.randrange(len(table))]


WARM_WORDS = ("羽绒", "鸭绒", "鹅绒", "棉服", "棉衣", "毛呢", "呢子", "加绒", "加厚", "保暖", "冬")


def _season_of(profile: dict) -> str:
    text = str(profile.get("title") or "")
    # 「轻薄羽绒」「秋冬薄款」这类：有保暖词就是秋冬，别被「薄」带成春夏
    if any(key in text for key in WARM_WORDS):
        return "秋冬"
    return "春夏" if any(key in text for key in ("夏", "春", "薄", "短袖")) else "秋冬"


def _tags(profile: dict, scene: dict | None, offset: int = 0) -> list[str]:
    tags = []
    style = profile.get("style_zh") or ""
    category = profile.get("category_zh") or ""
    material = profile.get("material_zh") or ""
    collar = profile.get("collar_zh") or ""
    unknown = category in ("", "单品")
    if style:
        tags.append(f"#{style}")
    if not unknown:
        tags.append(f"#{category}")
    if collar and collar not in ("长袖", "常规"):
        tags.append(f"#{collar}{category}" if not unknown else f"#{collar}")
    point = (profile.get("points") or [""])[0]
    if point and not unknown:
        tags.append(f"#{point}{category}")
    if material and material != category:
        tags.append(f"#{material}")
    loc = str((scene or {}).get("axes", {}).get("location") or "")
    if "office" in loc or "mall" in loc or "escalator" in loc:
        tags.append("#通勤穿搭")
    elif "coffee" in loc or "street" in loc or "convenience" in loc:
        tags.append("#日常穿搭")
    elif "park" in loc or "campus" in loc or "library" in loc:
        tags.append("#氛围感穿搭")
    else:
        tags.append("#日常穿搭")
    season_tags = SUMMER_TAGS if profile.get("season_zh") == "春夏" else SEASON_TAGS
    tags.append(_pick(random.Random(len(tags) + len(str(scene))), season_tags))
    if unknown:
        tags.append("#真人实拍")
    # 去重保序，再按变体轮转，避免三条标签完全一样
    out = []
    for tag in tags:
        if tag and tag not in out:
            out.append(tag)
    if out:
        head, tail = out[:2], out[2:]
        shift = offset % len(tail) if tail else 0
        tail = tail[shift:] + tail[:shift]
        out = head + tail
    return out[:4]


def write(profile: dict, scenes: Iterable[dict] = (), count: int = 3, seed: str = "") -> list[dict]:
    """生成 count 条 {title, body, topics} 文案变体（逐条换词，避免撞句）。

    同一次写入里，各篇尽量不再共用同一句（`used_lines`）：以前 4 篇共用 4 条池子，
    两篇会一字不差地撞「细节比路人款高级一档」那种句子，读起来像模板批量生成。
    """
    count = max(1, int(count))
    used_lines: set[str] = set()
    used_templates: set[str] = set()

    def pick_line(bank, rng):
        """从池子里挑一条还没用过的句式（都用过了再随机）。"""
        options = [line for line in bank if line not in used_templates] or list(bank)
        chosen = rng.choice(options)
        used_templates.add(chosen)
        return chosen

    def _pick_fresh(rng, table, used):
        options = [item for item in table if item not in used]
        return rng.choice(options or list(table))
    scenes = list(scenes or [])
    rng = random.Random(f"{seed}|{profile.get('title', '')}|{count}")
    season = _season_of(profile)
    # 秋冬款钩子列表与改前完全一致；春夏款去掉秋冬口吻的通用钩子
    hooks = list(HOOKS_BY_SEASON[season]) + [h for h in HOOKS if season == "秋冬" or h not in AUTUMN_HOOKS]
    style = profile.get("style_zh") or "简约"
    category = profile.get("category_zh") or "单品"
    material = copy_material(profile)       # 认不出就是空串，不再默认「针织」
    collar = profile.get("collar_zh") or "常规"
    detail = profile.get("detail_zh") or "门襟细节"
    fit = profile.get("fit_zh") or "宽松版型"
    variants = []
    has_category = category not in ("", "单品")
    has_collar = bool(collar) and collar not in ("常规", "长袖")
    is_bottom = category in BOTTOM_CATEGORIES
    if has_category:
        patterns = TITLE_PATTERNS
    else:
        patterns = TITLE_PATTERNS_NO_CAT_SUMMER if season == "春夏" else TITLE_PATTERNS_NO_CAT
    scene_bank = SUMMER_SCENE_LINES if season == "春夏" else SCENE_LINES
    if is_bottom:
        detail_bank, fit_bank, effects, pairings = BOTTOM_DETAIL_LINES, BOTTOM_FIT_LINES, BOTTOM_EFFECTS, TOPS
        if detail in ("门襟与走线", "门襟细节"):
            detail = "走线"
    else:
        detail_bank = DETAIL_LINES if has_collar else DETAIL_LINES_NO_COLLAR
        fit_bank, effects = FIT_LINES, EFFECTS
        if category == "连衣裙":
            pairings = SUMMER_OUTERS if _season_of(profile) == "春夏" else OUTERS
        else:
            pairings = LOWERS
    tag_profile = dict(profile, material_zh=material, season_zh=_season_of(profile),
                       points=selling_points(profile.get("title") or ""))
    short_hooks = list(SHORT_HOOKS_SUMMER if season == "春夏" else SHORT_HOOKS)
    used_titles = set()
    title_base = rng.randrange(97)
    for index in range(count):
        hook = hooks[index % len(hooks)] if index < len(hooks) else rng.choice(hooks)
        title = ""
        for _attempt in range(4):           # 三条变体标题别撞
            title = compose_title(rng, profile, material, short_hooks + hooks[:3], index + _attempt * count,
                                  style=str(profile.get("style_zh") or "").replace("色系", ""),
                                  base=title_base)
            if title not in used_titles:
                break
        if not title:
            title = _pick(rng, patterns).format(hook=hook, style=style, category=category)
        used_titles.add(title)
        # 同一个商品的多篇不能共用同一句（2026-12-19 运营反馈：两篇「做工…高级一档」一字不差）：
        # 整块重抽最多 6 次，直到四句话都没和前面几篇撞
        lines = []
        for _attempt in range(6):
            if is_bottom:
                second = (_pick(rng, BOTTOM_PLAIN_LINES) if detail in GENERIC_DETAILS + ("走线",)
                          else _pick(rng, detail_bank).format(collar=collar, detail=detail))
                points = selling_points(profile.get("title") or "")
                if points and rng.random() < 0.6:
                    second = _pick(rng, POINT_LINES).format(point=points[0])
            else:
                second = detail_line(rng, profile, collar, has_collar, detail)
            lines = [
                material_line(rng, profile, material),
                second,
                pick_line(fit_bank, rng).format(fit=fit, effect=_pick_fresh(rng, effects, used_lines)),
                pick_line(scene_bank, rng).format(lower=_pick(rng, pairings), style=style),
            ]
            if not (set(lines) & used_lines):
                break
        used_lines.update(line for line in lines if line)
        scene = scenes[index] if index < len(scenes) else (scenes[-1] if scenes else None)
        variants.append({
            "title": title[:TITLE_LIMIT],
            "body": "\n".join(lines)[:1000],
            "topics": _tags(tag_profile, scene, index),
        })
    return variants
