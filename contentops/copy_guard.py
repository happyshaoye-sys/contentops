# -*- coding: utf-8 -*-
"""文案面料检查：标题 / 正文 / 话题里只要出现**商品标题里没有的面料**，就不让发布。

为什么要有它（2026-12-15 查出来的）：
    素材大师的「看图写话」只看主图、不看商品标题，面料全靠猜——
    「摇粒绒」写成「羊羔毛」、「仿羊羔绒」丢了「仿」字写成「羊羔毛」、「兔毛」写成「皮草」、
    没有羊毛写成「羊毛开衫」。比对 1286 篇历史文案，33 篇面料对不上，28 篇已经发出去了。
    把便宜面料写成贵面料，在平台上可能被判虚假宣传。

规则（不管文案是哪套方式生成的，发布前统一过一遍）：
  1. 文案里提到的面料，必须在商品标题里出现过（或者被标题里更具体的面料涵盖：
     标题写「白鹅绒」，文案写「鹅绒」「羽绒」都行；反过来标题写「羽绒」、文案写「鹅绒」不行）。
  2. 商品标题写的是「仿××」「人造××」，文案里每次提到××都得带上「仿」/「人造」。
  3. 搭配建议里的面料不算（「配阔腿牛仔裤」「内搭针织衫」说的是别的衣服）。
  4. 商品标题没采到（或者采成了「用户评价·100+」这种页面文字）就没法核对：
     文案里只要提到面料就拦，提示先去素材中心重新采集。

入口：
    problems(product_title, title, body, topics) -> [str]       纯函数，方便单测和回放
    check_post(connection, product_id, shop_id, title, body, topics) -> str   拦截原因，空串=放行
"""
from __future__ import annotations

import re
import time

# ------------------------------------------------------------------ 面料词表
# 只收「面料/纤维」这类会被当成卖点、写错了就是虚假宣传的词。
# 毛绒 / 毛茸茸 / 加绒 / 加厚 这类说手感或工艺的词不算面料，不收。
MATERIAL_WORDS = (
    # 羽绒
    "白鹅绒", "鹅绒", "白鸭绒", "鸭绒", "羽绒",
    # 羊毛系
    "美利奴", "澳毛", "绵羊毛", "羊毛", "山羊绒", "羊绒", "羊羔毛", "羊羔绒", "羊驼毛", "马海毛", "兔毛", "兔绒",
    "貂绒", "貂毛", "水貂",
    # 呢
    "双面呢", "粗花呢", "毛呢", "呢子",
    # 绒类面料
    "摇粒绒", "抓绒", "德绒", "灯芯绒", "天鹅绒", "丝绒",
    # 皮
    "皮草", "真皮", "羊皮", "牛皮", "麂皮",
    # 丝麻棉与再生纤维
    "桑蚕丝", "真丝", "醋酸", "天丝", "莱赛尔", "莫代尔", "亚麻", "苎麻", "纯棉", "雪纺", "牛仔",
)
_BY_LENGTH = sorted(MATERIAL_WORDS, key=len, reverse=True)

# 标题里有 A → 文案里还可以说这些（A 是更具体的说法，涵盖后面的泛称）
IMPLIES = {
    "白鹅绒": ("鹅绒", "羽绒"), "鹅绒": ("羽绒",),
    "白鸭绒": ("鸭绒", "羽绒"), "鸭绒": ("羽绒",),
    "美利奴": ("羊毛",), "澳毛": ("羊毛",), "绵羊毛": ("羊毛",),
    "山羊绒": ("羊绒",),
    "羊羔毛": ("羊羔绒",), "羊羔绒": ("羊羔毛",),           # 同一种东西的两种叫法
    "兔毛": ("兔绒",), "兔绒": ("兔毛",),
    "貂绒": ("貂毛",), "貂毛": ("貂绒",), "水貂": ("貂毛", "貂绒"),
    "双面呢": ("毛呢", "呢子"), "粗花呢": ("毛呢", "呢子"), "毛呢": ("呢子",), "呢子": ("毛呢",),
    "摇粒绒": ("抓绒",),                                   # 摇粒绒是抓绒的一种；反过来不行
    "桑蚕丝": ("真丝",), "真丝": ("桑蚕丝",),
    "天丝": ("莱赛尔",),                                   # 天丝是莱赛尔的品牌名；反过来不能冒用品牌
}
FAKE_PREFIXES = ("仿", "人造", "仿真")

# 搭配语境：这些词后面紧跟的面料说的是别的衣服（「配阔腿牛仔裤」「内搭针织衫」「天冷套件羽绒服」）
PAIRING_CUES = ("搭配", "内搭", "外搭", "叠穿", "搭", "配", "换成", "换", "加一件", "套上", "套条",
                "套件", "套个", "套大衣", "天冷套", "外面套", "罩上", "摆脱", "告别")
PAIRING_WINDOW = 16
# 句子边界：搭配语境只在同一个小句里往回找（顿号不算边界：「搭配针织裤、牛仔裤或半裙」是一句）
_CLAUSE_END = re.compile(r"[，,。！!？?；;\n#|｜]")
# 衣服类别：面料后面紧跟的衣服名不属于商品本身的类别时，说的是别的衣服（卫衣正文里的「牛仔裤」）
GARMENT_FAMILIES = (
    ("bottom", ("裤", "裙")),
    ("outer", ("羽绒服", "棉服", "大衣", "外套", "夹克", "风衣", "派克", "西装")),
    ("vest", ("马甲", "马夹", "背心")),
    ("top", ("毛衣", "开衫", "卫衣", "衬衫", "T恤", "针织衫", "上衣", "打底")),
    ("shoes", ("鞋", "靴")),
    ("bag", ("包",)),
)
# 「采到的标题」是页面文字而不是商品名时，当成没有标题（素材库里真出现过）
_JUNK_TITLE = re.compile(r"^(用户评价|商品详情|宝贝详情|累计评价|问大家)")

# ------------------------------------------------------------------ 品类词表
# 2026-12-19：素材大师的文案是「看主图写话」。1101705636250（90 鹅绒羽绒服）的主图里模特是
# 法式微卷短发 → 上游直接写成假发文案（「法式微卷层次短发 减龄修颜利器」「轻薄透气微卷发套
# 打造高颅顶轮廓」加 #假发推荐），而它一个面料词都不含，原来的面料校验全放过去了。
# 规则：文案在讲「商品标题里完全没有的品类」→ 拦下（面料/品类各查一遍）。
# 商品名词（假发/发套…）一出现就拦；属性词（卷发/刘海/颅顶…）出现在标题或话题里就拦，
# 只在正文里出现时要求至少 2 个不同属性词才算（正文提一句模特发型不算跑题）。
CATEGORY_FAMILIES = (
    # (类别名, 商品名词, 属性词, 搭配语境豁免)
    ("发品", ("假发", "假发套", "发套", "发片", "接发", "补发", "发帘"), (
        "卷发", "直发", "短发", "长发", "微卷", "刘海", "发丝", "发质", "头皮", "颅顶", "头型",
        "发型", "染发", "蓬松发"), False),
    ("美妆", ("美瞳", "口红", "唇釉", "粉底", "眼影", "睫毛膏", "指甲油", "美甲", "香水", "面膜",
              "护肤品"), (), True),
    ("配镜", ("墨镜", "太阳镜", "眼镜", "镜片", "镜框"), (), True),
)
_CATALOG_WORDS = sorted({word for _name, nouns, attrs, _ok in CATEGORY_FAMILIES
                         for word in (*nouns, *attrs)}, key=len, reverse=True)


def usable_title(title: str) -> str:
    text = re.sub(r"\s+", "", str(title or ""))
    if len(text) < 8 or _JUNK_TITLE.match(text):
        return ""
    return text


def _scan(text: str, words=None):
    """按「长词优先」找出文本里的面料词，返回 [(词, 起点, 终点)]。"""
    words = _BY_LENGTH if words is None else words
    found, index = [], 0
    while index < len(text):
        hit = next((word for word in words if text.startswith(word, index)), None)
        if hit:
            found.append((hit, index, index + len(hit)))
            index += len(hit)
        else:
            index += 1
    return found


def _allowed_set(product_title: str) -> tuple[set[str], set[str]]:
    """(文案里允许出现的面料, 商品是「仿」的面料)。"""
    allowed, fakes = set(), set()
    for word, start, _end in _scan(product_title):
        allowed.add(word)
        allowed.update(IMPLIES.get(word, ()))
        before = product_title[max(0, start - 2):start]
        if any(before.endswith(prefix) for prefix in FAKE_PREFIXES):
            fakes.add(word)
            fakes.update(IMPLIES.get(word, ()))
    return allowed, fakes


def _families(text: str) -> set[str]:
    return {family for family, nouns in GARMENT_FAMILIES if any(noun in text for noun in nouns)}


def _other_garment(text: str, end: int, product_families: set[str]) -> bool:
    """面料词后面 3 个字以内跟着的衣服名，不属于商品的类别 → 说的是别的衣服。"""
    if not product_families:
        return False
    tail = text[end:end + 4]
    for family, nouns in GARMENT_FAMILIES:
        if any(tail.find(noun) in (0, 1, 2) for noun in nouns):
            return family not in product_families
    return False


def _in_pairing(text: str, start: int) -> bool:
    clause_start = 0
    for match in _CLAUSE_END.finditer(text, 0, start):
        clause_start = match.end()
    origin = max(clause_start, start - PAIRING_WINDOW)
    window = text[origin:start]
    for cue in PAIRING_CUES:
        position = window.rfind(cue)
        if position < 0:
            continue
        absolute = origin + position
        if cue == "搭" and text[absolute - 1:absolute] == "百":     # 「百搭」是形容词，不是搭配
            continue
        if cue == "配" and text[absolute + 1:absolute + 2] in ("色", "件"):  # 「配色」「配件」
            continue
        return True
    return False


def problems(product_title: str, title: str = "", body: str = "", topics=()) -> list[str]:
    """返回所有问题（空列表 = 通过）。每条形如「标题写了「羊羔毛」，商品标题里没有」。"""
    product = usable_title(product_title)
    allowed, fakes = _allowed_set(product) if product else (set(), set())
    product_families = _families(product)
    parts = [("标题", str(title or "")), ("正文", str(body or ""))]
    parts += [("话题", str(tag or "")) for tag in (topics or [])]
    out, seen = [], set()
    for where, text in parts:
        for word, start, end in _scan(text):
            if where == "正文" and (_in_pairing(text, start) or _other_garment(text, end, product_families)):
                continue
            # 「小羊毛衣」是小羊图案的毛衣，不是羊毛衣（商品标题里有「小羊」时才这么认）
            if word == "羊毛" and text[max(0, start - 1):start] == "小" and "小羊" in product \
                    and text[start + 2:start + 3] == "衣":
                continue
            if not product:
                key = ("no_title", word)
                if key not in seen:
                    seen.add(key)
                    out.append(f"{where}写了「{word}」，但商品标题没采到，没法核对面料（先去素材中心重新采集这个商品）")
                continue
            if word not in allowed:
                key = ("missing", word)
                if key not in seen:
                    seen.add(key)
                    out.append(f"{where}写了「{word}」，商品标题里没有这个面料")
                continue
            if word in fakes:
                before = text[max(0, start - 2):start]
                if not any(before.endswith(prefix) for prefix in FAKE_PREFIXES):
                    key = ("fake", word)
                    if key not in seen:
                        seen.add(key)
                        out.append(f"{where}写了「{word}」，商品是「仿{word}」，不能漏掉「仿」字")
    out.extend(_category_problems(product, parts, seen))
    return out


def _category_problems(product: str, parts, seen: set) -> list[str]:
    """文案在讲「商品标题里没有的品类」（假发/美妆/配镜）→ 说的是别的商品。"""
    found = []
    for name, nouns, attrs, pairing_ok in CATEGORY_FAMILIES:
        words = (*nouns, *attrs)
        if product and any(word in product for word in words):
            continue                      # 拿到标题且标题里有这个品类 → 商品就是这类，放行
        noun_hits, head_hits, body_attrs = [], [], []
        for where, text in parts:
            for word, start, _end in _scan(text, _CATALOG_WORDS):
                if word not in words:
                    continue
                if where == "正文" and pairing_ok and _in_pairing(text, start):
                    continue              # 「配一副黑框眼镜」说的是搭配，不是商品
                if word in nouns:
                    noun_hits.append((where, word))
                elif where == "正文":
                    body_attrs.append(word)
                else:
                    head_hits.append((where, word))
        if not (noun_hits or head_hits or len(set(body_attrs)) >= 2):
            continue
        if noun_hits:
            where, word = noun_hits[0]
            detail = f"{where}写了「{word}」"
        elif head_hits:
            where, word = head_hits[0]
            detail = f"{where}写了「{word}」"
        else:
            detail = "正文写了「" + "」「".join(dict.fromkeys(body_attrs)) + "」"
        key = ("category", name)
        if key in seen:
            continue
        seen.add(key)
        if not product:
            found.append(f"{detail}（{name}），但商品标题没采到，没法核对品类（先去素材中心重新采集这个商品）")
        else:
            found.append(f"{detail}（{name}），商品标题里没有这个品类，文案在讲别的商品")
    return found


def reason(found: list[str]) -> str:
    if not found:
        return ""
    head = "；".join(found[:3]) + (f"；另有 {len(found) - 3} 处" if len(found) > 3 else "")
    return f"文案和商品不符，已拦下不发布：{head}。可以点「按商品标题重写文案」修正"


# ------------------------------------------------------------------ 取商品标题
_TITLE_CACHE: dict[tuple[str, str], str] = {}
_MISS_CACHE: dict = {}
MISS_TTL = 120


def product_title(product_id: str, shop_id: str = "", connection=None, fresh: bool = False) -> str:
    """商品标题：素材库 / 生产任务 / 聚水潭-生意参谋 三个来源里**信息量最大的那个**。

    2026-12-20 改：以前按「素材库 → tasks → 聚水潭」取第一个非空的，结果 1106735834470
    素材库里存的是「百家好外套B1476H55642」（只有品类+款号），文案只能写出「外套，厚度能到初冬」；
    聚水潭那份是「百家好冬季复古美拉德毛领短外套女宽松气质加绒加厚毛绒夹克上衣」。
    现在把三个来源都拿到，挑最长的那个（标题越长信息越全：风格/面料/领型/卖点都在里面）。
    """
    key = (str(product_id or ""), str(shop_id or ""))
    if key in _TITLE_CACHE:
        return _TITLE_CACHE[key]
    if not fresh and time.monotonic() - _MISS_CACHE.get(key, -1e9) < MISS_TTL:
        return ""
    candidates = []
    try:
        from . import buyershow
        candidates.append(usable_title(buyershow._product_title(key[0], key[1])))
    except Exception:  # noqa: BLE001 - 取不到标题就当没有，由规则 4 兜底
        pass
    if connection is not None:
        try:
            for row in connection.execute(
                    "SELECT title FROM tasks WHERE product_id=? AND COALESCE(title,'')<>''"
                    " ORDER BY updated_at DESC LIMIT 5", (key[0],)):
                candidates.append(usable_title(row["title"]))
        except Exception:  # noqa: BLE001
            pass
        try:
            from . import style_catalog
            candidates.append(usable_title(style_catalog.title_of(connection, key[0])))
        except Exception:  # noqa: BLE001
            pass
    candidates = [title for title in candidates if title]
    title = max(candidates, key=len) if candidates else ""
    if title:
        _TITLE_CACHE[key] = title
        _MISS_CACHE.pop(key, None)
    else:
        # 没取到的 2 分钟后再试（运营可能刚补采了素材；批次页每几秒刷新一次，别每次都读盘）
        _MISS_CACHE[key] = time.monotonic()
    return title


def check_post(connection, product_id, shop_id, title, body, topics=()) -> str:
    """发布前检查。返回拦截原因（空串 = 放行）。"""
    if isinstance(topics, str):
        topics = [part for part in re.split(r"[\s,，]+", topics) if part]
    found = problems(product_title(product_id, shop_id, connection, fresh=True), title, body, topics)
    return reason(found)


def post_issue(connection, product_id, shop_id, title, body, topics=()) -> str:
    """列表页用的提示（不强制重读标题，走缓存）。空串 = 没问题。"""
    found = problems(product_title(product_id, shop_id, connection), title, body, list(topics or []))
    return "；".join(found[:2]) if found else ""
