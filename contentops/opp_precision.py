"""商机与候选商品的本地匹配。仅消费本条候选的证据，不读库、不提报。"""

from __future__ import annotations

import re
import unicodedata


def _normalize(text: str) -> str:
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).lower())
    for old, new in (
        ("马夹", "马甲"), ("背心", "马甲"), ("坎肩", "马甲"), ("羽绒衣", "羽绒服"),
        ("羽绒外套", "羽绒服"), ("鹅绒服", "鹅绒羽绒服"), ("鸭绒服", "鸭绒羽绒服"),
        ("衬衣", "衬衫"), ("半裙", "半身裙"), ("毛线衣", "毛衣"), ("体恤", "t恤"),
        ("假二件", "假两件"), ("假2件", "假两件"),
        ("深v领", "大v领"), ("菱形格", "菱格"), ("格子", "格纹"), ("卷边", "翻边"),
        ("九分长", "九分"), ("9分", "九分"), ("7分", "七分"), ("5分", "五分"),
        ("山羊绒", "羊绒"), ("绵羊毛", "羊毛"),
        ("褶裥", "褶皱"), ("百折", "百褶"), ("极简主义", "极简"), ("烘焙", "烘培"),
    ):
        text = text.replace(old, new)
    return re.sub(r"(中长|短|长)(?=外套|羽绒服|大衣|上衣)", r"\1款", text)


# 先判断实物品类，避免把「羽绒马甲」「西装裤」「开衫卫衣」当作羽绒服、西装、针织开衫。
_CATEGORIES = {
    "套装": r"套装|(?<!假)两件套|三件套",
    "连衣裙": r"连衣裙|连身裙",
    "半身裙": r"半身裙",
    "裙": r"裙",
    "裤": r"裤",
    "马甲": r"马甲",
    "羽绒服": r"羽绒服",
    "棉服": r"棉服|棉衣|棉袄",
    "大衣": r"大衣|毛呢外套",
    "风衣": r"风衣",
    "夹克": r"夹克|茄克",
    "西装": r"西装|西服",
    "卫衣": r"卫衣",
    "衬衫": r"衬衫",
    "打底衫": r"打底衫|打底上衣",
    "t恤": r"t恤",
    "开衫": r"开衫",
    "针织衫": r"针织衫|针织上衣|毛衣|(?<!羊)毛衫|(?<=羊毛)衫|(?<=羊绒)衫",
    "上衣": r"上衣",
    "外套": r"外套",
}


def _category(text: str) -> str:
    return next((key for key, pattern in _CATEGORIES.items() if re.search(pattern, text)), "")


def _compatible(core: str, title: str) -> bool:
    actual = _category(title)
    if core == actual:
        return True
    if core == "针织衫" and actual == "开衫":
        return bool(re.search("针织|毛衣|毛衫|羊毛|羊绒", title))
    if core == "t恤" and actual == "打底衫":
        return "t恤" in title
    if core == "裙":
        return actual in {"半身裙", "连衣裙"}
    if core == "外套":
        return actual in {"大衣", "风衣", "夹克", "西装", "棉服", "羽绒服"}
    if core == "上衣":
        return actual in {"针织衫", "开衫", "衬衫", "t恤", "打底衫", "卫衣"}
    return False


# 同一维度取最长词，避免半高领命中高领、中长款命中长款、酒红命中正红等。
_DIMENSIONS = {
    "领型": "半高领 高领 低领 立领 大v领 v领 圆领 翻领 polo领 亨利领 方领 一字领 u领 无领",
    "衣长": "中长款 长款 短款 超短款",
    "袖长": "长袖 短袖 无袖 中袖 五分袖 七分袖 九分袖",
    "裤长": "九分 七分 五分 八分 长裤 短裤",
    "腰线": "高腰 中腰 低腰",
    "厚度": "轻薄 加厚 厚实",
    "织纹": "平纹 斜纹",
    "面料": "羊毛 羊绒 仿羊绒 仿羊毛 马海毛 纯棉 莫代尔 真丝 仿真丝",
    "裤料": "牛仔 皮裤 皮质 pu皮 卫裤",
    "颜色": ("无花果 糖果 奶白 米白 纯白 白 黑 深灰 浅灰 灰 正红 大红 酒红 枣红 红 "
             "浅蓝 深蓝 藏蓝 藏青 牛仔蓝 蓝 粉红 粉 紫 米 杏 驼 卡其 棕 咖啡 绿 黄 橙"),
}
_DIMENSION = {word: dim for dim, words in _DIMENSIONS.items() for word in words.split()}
_DETAILS = (
    "白鸭绒 白鹅绒 鸭绒 鹅绒 羽绒 针织 混纺 加绒 灯芯绒 皮草 麂皮 蕾丝 缎面 费尔岛 "
    "菱格纹 菱格 格纹 波点 条纹 假两件 简约 极简 廓形 直筒 阔腿 微喇 桶型 弯刀 "
    "落肩 连帽 毛领 收腰 宽松 修身 翻边 软糯 镂空 褶皱 流苏 绒感 拼接 撞色 复古 "
    "运动 系带 软壳 排骨 迷笛 麻花编织"
).split()
_TOKEN = re.compile("|".join(sorted([*_DIMENSION, *_DETAILS], key=len, reverse=True)))
_EQUIVALENT = {"菱格纹": "菱格", "大红": "正红", "皮质": "皮裤", "pu皮": "皮裤"}


def _attributes(text: str) -> set[str]:
    text = re.sub(r"(?:非|仿制|不含|无)(?:羊毛|羊绒|真丝|羽绒|牛仔|皮质|袖口)", "", text)
    words = {_EQUIVALENT.get(w, w) for w in _TOKEN.findall(text)}
    if "白鸭绒" in words:
        words.add("鸭绒")
    if "白鹅绒" in words:
        words.add("鹅绒")
    if words.intersection({"鸭绒", "鹅绒"}):
        words.add("羽绒")
    return words


def _result(mode: str, score: int, reason: str, evidence: list[str]) -> dict:
    return {"mode": mode, "score": score, "ok": score >= 80, "reason": reason, "evidence": evidence}


def _category_match(trend: str, core: str, title: str) -> dict:
    if not _compatible(core, title):
        return _result("category", 0, f"品类不一致，要求{core}，标题为{_category(title) or '未知'}", [])
    evidence = [f"标题品类「{core}」"]
    # 复合品类的词根不可重复算属性。「牛仔裤」「皮裤」本身还需要独立款式证据。
    rest = re.sub(_CATEGORIES[core], "", trend, count=1)
    if core == "裤":
        rest = trend
    wanted = _attributes(rest)
    residual = re.sub(r"色|款|女|男|裤|风|穿搭", "", _TOKEN.sub("", rest))
    if residual:
        wanted.add(residual)
    if not wanted or (core == "裤" and wanted <= {"牛仔", "皮裤", "长裤", "短裤", "卫裤"}):
        return _result("category", 35, "只有品类，缺少可核实的独立属性", evidence)
    actual = _attributes(title)
    if residual and residual in title:
        actual.add(residual)
    missing = []
    for key in sorted(wanted):
        dim = _DIMENSION.get(key)
        others = sorted(w for w in actual if dim and _DIMENSION.get(w) == dim and w != key)
        if others and (key not in actual or dim not in {"面料", "颜色"}):
            return _result("category", 0, f"{dim}冲突，要求{key}，标题含{'、'.join(others)}", evidence)
        if key not in actual:
            missing.append(key)
        else:
            evidence.append(f"标题属性「{key}」")
    if missing:
        return _result("category", 35 + 35 * (len(wanted) - len(missing)) // len(wanted),
                       f"标题缺少{'、'.join(missing)}证据", evidence)
    return _result("category", min(100, 82 + 5 * len(wanted)), "品类一致，指定属性全部命中", evidence)


# 每组需同时满足各列，各列内可任选一项。通用词只用于佐证，不独立触发风格。
_STYLES = {
    "学院": (("学院风|学院系|学院派|常春藤|preppy",),
           ("学院风|学院系|格纹|徽章|校徽|领带|菱格", "百褶裙|针织开衫|针织马甲|领结|polo领|西装")),
    "软质通勤": (("通勤|职场", "软糯|柔软|柔垂|垂坠|飘带|真丝|羊绒|软质"),),
    "极简": (("极简|cleanfit",), ("简约", "纯色|净色", "低饱和|无装饰")),
    "抗冷空气|抗冻": (("御寒|抗冻|抗寒|防寒", "羽绒服|棉服|大衣", "加厚|防风|厚实"),),
    "克制智性|知识分子": (("知识分子|智性风|智识风",), ("书卷气|高知", "衬衫|西装|眼镜")),
    "泡芙": (("泡芙", "羽绒|棉服|蓬松|面包服|云朵"),),
    "烘培": (("美拉德|焦糖|巧克力|可可色", "毛绒|毛领|羊毛|针织|灯芯绒|麂皮"),),
    "松弛体积": (("廓形|茧型|茧形|蓬松|超大版", "松弛|慵懒|落肩|oversize"),),
    "噪点杂色": (("杂色|混色纱|花灰|斑点纱|花纱", "针织|毛衣|呢料|粗纺"),),
    "静奢": (("静奢|老钱风", "低饱和|浅灰|米白|驼色|浅色"),),
    "高知飒女|高智英气": (("高智|高知|智性", "英气|飒爽|垫肩|挺括|西装"),),
    "返潮复古": (("复古|古着", "费尔岛|灯芯绒|做旧|格纹|美式|港风|美拉德|麂皮"),),
    "手作": (("手作|手工", "编织|刺绣|钩花|棒针|钩针"),),
    "奶系|奶油": (("奶油|奶白|奶杏|奶黄", "软糯|甜美|蝴蝶结|毛绒|绒感|低饱和"),),
    "田园": (("田园风|田园系",), ("碎花|小花刺绣", "荷叶边|泡泡袖|蕾丝|棉麻")),
    "叠叠乐|多层次|洋葱式": (("叠穿|层次感", "马甲|假两件|衬衫|开衫"), ("假两件", "拼接|撞色")),
    "硬朗摩登": (("硬朗|挺括|垫肩", "皮衣|机车|双排扣|西装"),),
    "古早": (("古早|怀旧|港风", "复古|水洗|做旧"),),
    "智性千金": (("千金风|小香风", "智性|高知|衬衫|粗花呢"),),
    "线雕": (("线雕|立体剪裁|立体裁剪", "收腰|廓形|分割线"),),
    "甜丧": (("甜丧|暗黑甜美",), ("暗黑|丧系", "蕾丝|蝴蝶结|甜美")),
    "旧银幕": (("老电影|旧银幕|电影感", "复古|古着|法式"),),
    "柔糙": (("粗针|粗纺|粗棒针", "软糯|柔软|慵懒"),),
    "植物学家": (("枝叶|植物印花|花草刺绣|树叶", "森系|田园|亚麻|棉麻"),),
    "古着森系": (("古着|复古", "森系|森女"),),
    "西部": (("西部风|西部牛仔",), ("麂皮|牛仔", "流苏|牛仔帽|西部靴")),
    "摇滚|朋克": (("摇滚|朋克", "铆钉|皮衣|金属链|破洞|机车"),),
    "华丽复古": (("复古|古着", "丝绒|亮片|珠饰|烫金|蕾丝|宫廷"),),
    "轻新粉质": (("浅粉|粉色|淡粉|樱花粉", "低饱和|浅色", "轻薄|雪纺|薄纱|柔软"),),
    "甜心碎花": (("碎花", "甜美|甜心|蝴蝶结|蕾丝|荷叶边|泡泡袖"),),
    "轻运动": (("轻运动|运动风|瑜伽", "浅色|低饱和|柔和", "速干|抽绳|跑步|运动裤|卫衣"),),
    "幻彩格纹": (("格纹", "多彩|彩色|幻彩|彩虹|渐变色"),),
    "萎系": (("萎系|颓废", "松弛|宽松|落肩"),),
    "东方新奢|中式": (("新中式|国风|东方", "盘扣|旗袍|真丝|提花|刺绣"),),
    "野奢": (("野奢|狩猎|猎装", "皮草|麂皮|皮革|毛领"),),
    "反叛": (("反叛|朋克|机车", "皮衣|铆钉|金属链|破洞"),),
    "拿破仑": (("军装|军礼服|拿破仑", "双排扣|肩章|金扣|立领"),),
    "野性复古": (("复古|古着", "豹纹|蛇纹|斑马纹|动物纹|皮草"),),
    "豹纹": (("豹纹",),),
    "繁荣": (("鎏金|烫金|金线|珠宝", "刺绣|宫廷|巴洛克|华丽|繁复"),),
    "农场": (("农场|乡村|西部", "甜酷|牛仔|格纹|背带"),),
    "得体": (("通勤|职场", "西装|衬衫|西服|西裤", "简约|极简|纯色"),),
    # 2026-12-30：趋势名本身就点明了可核实的客观特征，标题也明确写出时，
    # 单条件即可判定（与「豹纹」「灯芯绒」同口径）。这些趋势之前未收录，
    # 只能要求完整风格名出现在标题，导致实际 0 匹配。只收材质/图案/结构/穿法，
    # 不根据描述里的“氛围、审美、低饱和”等抽象词外推，也不降低 ≥80 门槛。
    "双排扣": (("双排扣",),),
    "费尔岛": (("费尔岛",),),
    "街头丹宁": (("丹宁|牛仔",),),
    "毛革拼接": (("皮毛一体|毛革",),),
    "纸片叠穿|轻量叠搭": (("叠穿|叠搭",),),
    "灯芯绒": (("灯芯绒",),),
}


def _style_match(trend: str, title: str, visual: dict) -> dict:
    sources = [("标题", title)]
    for key in ("styles", "features", "colors"):
        values = visual.get(key)
        if isinstance(values, (tuple, list)):
            sources.extend(("主图", _normalize(v)) for v in values if isinstance(v, str))
    rules = next((rules for trigger, rules in _STYLES.items() if re.search(trigger, trend)), ())
    # 未收录的风格要求完整名称，不用“风、感、复古、时髦”之类的碎片猜。
    if len(trend) >= 3 and re.search(r"(?<![非不])" + re.escape(trend), title):
        return _result("style", 100, "标题明确标注商机风格", [f"标题「{trend}」"])
    if not rules:
        return _result("style", 0, "该风格尚未收录可核实的关键词规则，标题也未出现完整风格名", [])
    best = []
    for rule in rules:
        hits = []
        for pattern in rule:
            for source, text in sources:
                match = re.search(pattern, text)
                if match and not (match.start() and text[match.start() - 1] in "非不"):
                    hits.append(f"{source}「{match.group()}」")
                    break
        if len(hits) == len(rule) and any(hit.startswith("标题") for hit in hits):
            score = 93 if len(rule) == 1 else 80 + 4 * len(rule)
            return _result("style", score, "风格证据命中，" + "、".join(hits), hits)
        if len(hits) > len(best):
            best = hits
    return _result("style", 25 * len(best), "风格证据不足，未满足明确风格词或特征组合", best)


def evaluate(trend: str, title: str, visual: dict | None = None) -> dict:
    """按品类属性或风格证据打分。旧图仅补充风格判断，不推断成分、货号或当前配色。"""
    trend, title = _normalize(trend), _normalize(title)
    core = _category(trend)
    if not trend or not title or trend.isnumeric() or title.isnumeric() or (not core and title == trend):
        return _result("category" if core else "style", 0, "缺少独立的商机名或商品标题", [])
    if core:
        return _category_match(trend, core, title)
    return _style_match(trend, title, visual if isinstance(visual, dict) else {})
