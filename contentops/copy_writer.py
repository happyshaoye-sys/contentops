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
import re
from typing import Iterable

# 2026-12-19 运营反馈「文案太 low」：把「氛围感拉满 / 一眼心动 / 穿到哭」这类堆词钩子换成
# 说人话、能对上商品细节的说法（版型、领口、厚度、叠穿），标题仍受 20 字上限约束。
# 2026-12-19 运营定调：**小红书口吻**（第一人称体验、说人话、少量 emoji），仍然只写商品标题里
# 能核对的事实（品类/面料/领型/卖点），不编面料、不编数值。
HOOKS = (
    # 显瘦 / 版型
    "谁懂，真的一点不臃肿", "显瘦但不勒", "宽松也不压个子", "藏肉又不空荡", "腰线这块很加分",
    # 厚度 / 保暖
    "厚度刚刚好", "叠穿一件也不挤", "冷天穿它不冻", "风大的时候刚好", "上身暖得很直接",
    # 质感 / 细节
    "面料比预期好", "手感比想的软", "做工挑不出毛病", "摸着就不像便宜货", "细节比图片还清楚",
    # 百搭 / 日常
    "配色不挑人", "随便配都好看", "出门被问了好几次", "上身有点小惊喜", "领口一点都不松垮",
    "通勤也能穿", "一整个秋冬都在穿",
)
HOOKS_BY_SEASON = {
    "秋冬": ("秋冬穿它不臃肿", "厚度能穿到初冬", "套外套也不挤", "秋风一起就穿它",
             "入冬第一件是它", "冷空气来了正好", "初冬穿刚刚好", "这个季节最百搭"),
    "春夏": ("薄薄一件不闷汗", "清爽透气不黏身", "抬手也不勒", "春游穿正合适",
             "晴天上身很轻", "夏天穿也不闷", "通勤不闷汗", "上身轻得很舒服"),
}

MATERIAL_LINES = (
    "到手第一反应是{material}好软，贴身穿不扎，",
    "{material}摸上去软软的，有点像云朵那种手感🤍",
    "穿了三天说点实话：{material}不闷，透气挺好，",
    "细节控看这里：{material}的肌理很有层次，",
    "{material}贴脖子不扎，脖子怕痒的也能穿，",
    "{material}不太起球，配黑色内搭也放心，",
    "{material}织得细密，逆光看也不透，",
    "{material}带点弹性，抬手弯腰也不勒，",
    "摸起来是那种细软的{material}，不粗糙，",
    "{material}纱线挺稳，揉一把也不怎么皱，",
    # 2026-12-24 扩容（10 → 22）：40 个真实商品 × 6 篇的撞句体检里，
    # 这一句池是最大的瓶颈（「针织不太起球…」被 10 个商品共用）。
    "{material}上手的垂感挺顺，不会硬邦邦的，",
    "{material}的近看纹理很匀，没有跳纱，",
    "{material}摸着不毛躁，敏感肌也敢贴身穿，",
    "近看{material}的颗粒感挺细腻，不显廉价，",
    "{material}的光泽是哑光那种，不反光，",
    "{material}这个手感很难得，介于厚实和轻盈之间，",
    "实物比图片还看得出{material}的质感，",
    "{material}凑近看没有杂色，颜色很干净，",
    "{material}的厚度均匀，没有一块厚一块薄，",
    "{material}摸一把就知道是认真挑的料子，",
    "穿两天再摸{material}，也没起毛球，",
    "{material}贴皮肤不闷，坐一天也不难受，",
)

# 2026-12-24：把「引导语 × 主句」再乘一层 —— 句子数从 22 直接到 22×10。
# 只在主句读得通的位置加（面料句结尾多是逗号，可接后半句；细节/卖点句加前置引导）。
MATERIAL_TAILS = (
    "", "", "",                     # 一部分不加，保留原来的短句节奏
    "这点比想象中加分。",
    "摸过就记住了。",
    "贴身穿的感受很直接。",
    "这个细节我给满分。",
    "不是那种廉价的质感。",
    "同事上手也问了链接。",
    "穿出门被夸过两次。",
    "自己在家翻来覆去看了好几遍。",
)
DETAIL_LEADS = (
    "", "", "",
    "再细看：",
    "有个细节想单独说：",
    "容易忽略的一点是",
    "必须夸一句，",
    "近看才发现，",
)
POINT_LEADS = (
    "", "", "",
    "最喜欢的一点：",
    "专门说下",
    "记忆点就在",
    "值得单独讲的是",
    "别人先注意到的就是",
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
    "down": (("一上身就知道是{material}，轻，但真的不冷，", "捏一把会回弹，{material}锁温这块我信了☁️",
              "怕冷星人放心，{material}一点不笨重，", "站在风口试了一下，{material}挡风是够的，",
              "{material}蓬得很均匀，不是那种一压就塌的，", "{material}轻到像没穿，出门是真不冷，",
              "挤地铁也不闷，{material}上身不压身，", "零下的风也扛住了，{material}没吹牛，",
              "南方湿冷也顶得住，{material}给的安全感，"),
             ("一上身就知道是羽绒，轻，但真的不冷，", "捏一把会回弹，锁温这块我信了☁️",
              "站风口试了一下，挡风是够的", "蓬得很均匀，不是那种一压就塌的",
              "轻到像没穿，出门是真不冷，", "挤地铁也不闷，上身不压身，")),
    "padded": (("填充挺实在，挡风是够用的，", "厚薄刚好，穿上不显得鼓，",
                "{material}填充压得匀，摸着不结块，", "{material}上身不臃肿，通勤也扛得住，",
                "压过几次也不跑棉，还是原来那个厚度，", "{material}厚薄刚好，秋天穿不闷，"),
               ("填充挺实在，挡风是够用的，", "厚薄刚好，穿上不显得鼓，",
                "填充压得匀，摸着不结块，", "上身不臃肿，通勤也扛得住，",
                "压过几次也不跑棉，还是原来那个厚度，", "厚薄刚好，秋天穿不闷，")),
    "wool": (("{material}呢面细腻，有垂感还压得住风", "{material}摸一下就知道不廉价，挺括顺滑，",
              "{material}压得住风，里面搭一件也够暖", "{material}表面是细密绒感，近看很有质感",
              "{material}有厚度但不憋，穿一天也舒服", "{material}这点分量刚好，风一吹不贴身"),
             ("呢面细腻，有垂感还压得住风", "摸一下就知道不廉价，挺括顺滑",
              "压得住风，里面搭一件也够暖", "表面是细密绒感，近看很有质感",
              "有厚度但不憋，穿一天也舒服", "分量刚好，风一吹不贴身")),
    # 标题里没有「呢」的羊毛/羊绒外套（夹克、抓绒拼接等）：不写呢面
    "wool_plain": (("{material}手感细腻，暖又不显厚重，", "{material}摸起来很温润，是有分量那种，",
                    "{material}暖但不闷，里面搭白T也不扎", "{material}上身软糯，肩线不扎脖子",
                    "{material}这点厚度正好，秋天穿不闷", "{material}质感很稳，近看也不毛躁"),
                   ("手感细腻，暖又不显厚重，", "摸起来很温润，是有分量那种，",
                    "暖但不闷，里面搭白T也不扎", "上身软糯，肩线不扎脖子",
                    "厚度正好，秋天穿不闷", "质感很稳，近看也不毛躁")),
    "soft": (("{material}软软的很亲肤，贴身穿也不闷，", "摸起来软乎乎的，{material}暖和不扎，",
              "{material}不太掉毛，浅色内搭也放心", "{material}手感绵密，抱着很舒服",
              "{material}贴脖子不扎，一整天都舒服", "{material}厚实但不笨，冬天穿够",
              "外面摸着软，里面也不糙，{material}挺稳", "{material}暖得很直接，风一吹也不透"),
             ("软软的很亲肤，贴身穿也不闷，", "手感比想象中好，穿一天也舒服，",
              "不太掉毛，浅色内搭也放心", "手感绵密，抱着很舒服",
              "贴脖子不扎，一整天都舒服", "厚实但不笨，冬天穿够",
              "外面摸着软，里面也不糙，手感挺稳", "暖得很直接，风一吹也不透")),
    "drape": (("{material}手感顺滑，垂感很自然", "上身清爽不贴身，走起来有点飘",
               "{material}垂坠感是那种不用熨也好看的", "{material}不贴腿，走两步就带风",
               "{material}有光泽但不反光，质感在线", "{material}透气不闷，坐一天也不燥",
               "{material}垂得下来，不会硬邦邦地支着", "{material}上身轻，走起来很飘"),
              ("面料垂感很好，走起来有点飘", "垂坠感很自然，上身清爽不闷",
               "垂坠感是那种不用熨也好看的", "不贴腿，走两步就带风",
               "有光泽但不反光，质感在线", "透气不闷，坐一天也不燥",
               "垂得下来，不会硬邦邦地支着", "上身轻，走起来很飘")),
    "crisp": (("{material}挺括有型，穿一天也不塌，", "{material}清爽透气，不太容易起皱，",
               "{material}有点筋骨感，上身线条很干脆", "{material}不软塌，拍照也立得住",
               "{material}洗完抖两下就平，省得熨", "{material}挺却不硬，抬手也不别扭",
               "{material}这版型撑得住，坐着也不皱成一团", "{material}上身有型，配平底鞋也利落"),
              ("挺括有型，穿一天也不塌", "清爽透气，不太容易起皱",
               "有点筋骨感，上身线条很干脆", "不软塌，拍照也立得住",
               "洗完抖两下就平，省得熨", "挺却不硬，抬手也不别扭",
               "这版型撑得住，坐着也不皱成一团", "上身有型，配平底鞋也利落")),
    "generic": (("到手摸了一下，手感比预期好，", "质感在线，上身舒服不闷，",
                 "细节比想的用心，翻到内里也整齐", "不挑内搭，随便配都不出错",
                 "厚度适合现在这个季节，不闷也不单薄", "版型没踩雷，上身比图片更顺眼",
                 "摸起来比想的扎实，不是软趴趴那种", "上身没负担，一整天都自在"),
                ("手感比预期好，上身舒服不闷，", "做工比想的扎实，不是那种一捏就塌的",
                 "翻到内里看也整齐，不是随便做的", "不挑内搭，随便配都不出错",
                 "厚度适合现在这个季节，不闷也不单薄", "版型没踩雷，上身比图片更顺眼",
                 "摸起来比想的扎实，不是软趴趴那种", "上身没负担，一整天都自在")),
}

# 下装：没有领口/肩线，搭配写上装
BOTTOM_DETAIL_LINES = (
    "腰头和{detail}都收得很利落，整条不显单调。",
    "喜欢{detail}这一处，凑近看也经得起看。",
    "{detail}做得挺讲究，坐下起身也不怎么皱。",
    "腰头不勒肚子，{detail}也处理得干净。",
    "侧缝走线很稳，{detail}这块也没敷衍。",
    "{detail}做得细，坐下来也不觉得挤。",
    "下摆收得利落，{detail}也不花哨。",
    "{detail}这点最容易被省，这条反而做足了。",
    "看细节：腰头、侧缝和{detail}都很干净。",
    "{detail}收得干脆，整条看着很干净。",
)
BOTTOM_FIT_LINES = (
    "{fit}，胯宽也不怕，{effect}。",
    "{fit}，坐下不勒，{effect}。",
    "{fit}留了余量，{effect}，走路不绊脚。",
    "{fit}，腿粗也能穿，{effect}。",
    "腰线落得刚好，{fit}，{effect}。",
    "{fit}，蹲下起身也自在，{effect}。",
    "胯部有余量，{fit}不夹腿，{effect}。",
    "{fit}，站着坐着都不绷，{effect}。",
    "{fit}，小腹这块也不显，{effect}。",
)
BOTTOM_PLAIN_LINES = (
    "腰头做得很利落，整条不显单调。",
    "走线细密平整，凑近看也不糊弄。",
    "接缝处理得干净，内里也整齐。",
    "侧缝走得很匀，翻过来看也整齐。",
    "腰头不勒肚子，穿一天也不难受。",
    "下摆收得利落，没有多余线头。",
    "口袋位置开得刚好，不显鼓。",
    "拉链顺滑，拉到底也不卡。",
    "整条没有多余线头，做工看着扎实。",
    "腰侧剪裁干净，坐下来也不堆。",
    "缝线均匀，边角都收得利落。",
    "内里是包边做的，翻出来也整齐。",
)
BOTTOM_EFFECTS = ("腿型看着更直", "显高显腿长", "胯宽也不明显", "比例看着更挺", "腰线出来了",
                  "腿显得更长", "小腹这块不明显", "胯线更平顺", "垂感更顺", "走路不绊脚",
                  "显瘦不紧绷", "轮廓更干净")
TOPS = ("短款针织开衫", "白色衬衫", "宽松卫衣", "修身打底衫", "短款羽绒服", "西装外套",
        "燕麦色毛衣", "小黑外套", "条纹衬衫", "短款棉服")
# 连衣裙：搭配写外套（按季节分）
OUTERS = ("短款针织开衫", "牛仔外套", "西装外套", "短款羽绒服", "长款大衣",
          "羊毛短外套", "黑色皮衣", "短款棉服", "风衣", "毛呢大衣")
SUMMER_OUTERS = ("薄款针织开衫", "牛仔外套", "防晒衬衫", "小西装", "薄风衣", "亚麻罩衫")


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


def material_line(rng: random.Random, profile: dict, material: str, avoid=()) -> str:
    family = material_family(profile, material)
    # 2026-12-24：其它面料族的池子只有 6~9 条（羽绒/棉/毛呢/垂感…），同族商品一多就撞句，
    # 也吃同一套收尾池（只有逗号结尾的半句才会被接，见 _expand）
    tails = MATERIAL_TAILS
    if family == "knit":
        material = material or "针织"   # 针织族本来就是针织，沿用原来的句子
        # 2026-12-20：以前普通针织只放开前 3 句，一个商品写 8 篇就撞 6 次 —— 现在整池都能用
        bank = MATERIAL_LINES
    else:
        with_name, without_name = FAMILY_LINES[family]
        bank = with_name if material else without_name
    return _avoid_pick(rng, bank, avoid, tails=tails, material=material)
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
# 2026-12-20 运营反馈：光合标题「针织衫｜好搭」太敷衍（只有品类 + 空钩子，5 个字）。
# 现在：① 品类前面尽量带上风格词/领型（慵懒连帽针织衫）；② 钩子换成有信息量的说法；
#       ③ 拼出来不足 MIN_TITLE_LEN 字的候选直接跳过，换下一个句式/钩子再试。
MIN_TITLE_LEN = 9
TITLE_SHAPES = (
    "{core}｜{hook}",
    "{hook}！{core}",
    "这件{core}{tail}",
    "{core}，{hook}",
    # 2026-12-20 第二批扩容：一个商品 8 篇，4 个句式不够轮
    "{core}｜{tail}",
    "{hook}，这件{core}",
    "{core}{tail}",
)
TITLE_TAILS = ("真心推荐", "有点上头", "很惊喜", "不踩雷", "说点实话",
               "越穿越喜欢", "值得入手", "很百搭", "穿着踏实", "闭眼入不亏")
SHORT_HOOKS = ("不臃肿显瘦", "有点上头", "百搭不挑人", "真心推荐", "很有氛围感", "通勤也能穿",
               "显瘦不臃肿", "冷天也不怕", "手感比想的软", "细节很耐看", "上身很轻盈",
               "随便配都好看", "厚度刚刚好", "不挑身高")
SHORT_HOOKS_SUMMER = ("薄而不透", "清爽不闷", "显瘦显腿长", "好搭不挑人", "轻盈好穿",
                      "透气不黏身", "一整天都清爽", "抬手也不勒", "配色很夏天",
                      "上身很轻", "通勤不闷", "晒太阳也好看")
# 第二句（细节）：有卖点写卖点；没有就别硬拼「门襟与走线」
POINT_LINES = (
    "{point}是这件的记忆点，近看也耐看。",
    "最喜欢{point}这一处，简单但不容易撞衫。",
    "{point}一上身就看得出来，不用多解释。",
    "{point}做得有想法，不是随手拼的款。",
    # 2026-12-20 扩容（4 → 10）：有卖点的商品一次写 8 篇，4 句必然撞
    "{point}这一处最耐看，越看越顺眼。",
    "喜欢{point}的细节，不张扬但很讲究。",
    "{point}不是印上去那种，实拍也不掉质感。",
    "{point}这块细节，路人看了也会问链接。",
    "{point}做得很克制，配素色也不单调。",
    "{point}近看才发现的用心，远看也不花哨。",
    # 2026-12-24 扩容（10 → 20）：撞句体检里 POINT 池只有 10 条，同卖点商品互相撞
    "{point}这一点做得挺聪明，不费力的好看。",
    "{point}是那种越看越有意思的处理。",
    "买之前就冲着{point}，到手没失望。",
    "{point}这块处理得很顺，不是硬加的。",
    "{point}配这件刚好，多一分就过了。",
    "翻到{point}那里，才觉得这钱花得值。",
    "{point}是这件的灵魂，别处都没它出彩。",
    "{point}这种细节，一般只在贵一点的款上有。",
    "别家同款很少做{point}这一处。",
    "{point}让整件看着不止这个价。",
)
POINT_COLLAR_LINES = (
    "{collar}加上{point}，这一处的层次就出来了。",
    "{collar}很修饰脸型，{point}又让它不像基础款。",
    "{collar}收得住，{point}也做得克制，整体不花哨。",
    "{collar}配上{point}，整件就不像纯基础款了。",
    "{collar}这一处最显脸小，{point}又加了一点细节。",
    "{collar}和{point}的比例刚好，不会看着太满。",
    "先看到{point}，再看{collar}，两处都不抢戏。",
    "{collar}配{point}，日常穿也不腻。",
    # 2026-12-24 扩容（8 → 14）
    "{collar}显脸小，{point}又加了记忆点。",
    "{collar}是干净线条，{point}补了层次感。",
    "两处都是重点：{collar}和{point}，但都不抢戏。",
    "{point}让{collar}这块更有看头。",
    "{collar}的弧线配上{point}，一点不单调。",
    "近看{collar}，远看{point}，怎么看都不腻。",
)
PLAIN_DETAIL_LINES = (
    "走线细密平整，凑近看也经得起看。",
    "版型和做工都扎实，翻过来看内里也整齐。",
    "接缝处理得干净，没有多余线头。",
    "肩缝和下摆都收得平整，不硌人。",
    # 2026-12-19：只有一个商品一次要 8 篇时，4 句细节句必然反复撞 → 补到 8 句
    "整件翻来覆去看了几遍，做工没得挑。",
    "内里收得整齐，没有多余的浮线。",
    "下单前还担心做工，到手发现是想多了。",
    "缝线走得匀，边角也收得利落。",
    # 2026-12-20 扩容（8 → 12）：一个商品一次写 8~9 篇，细节句也要够
    "边角都收得利落，没有多余线头。",
    "做工是那种挑不出毛病的。",
    "整件翻过来看，走线都很匀。",
    "线头很少，细节做得挺认真。",
)
PLAIN_COLLAR_LINES = (
    "{collar}把颈线修饰得很干净，整件利落不拖沓。",
    "喜欢这个{collar}，上身显得精神又利落。",
    "{collar}开得刚刚好，配什么都不突兀。",
    # 2026-12-20 扩容（3 → 10）
    "{collar}不压脖子，低头也不挤。",
    "这个{collar}挺修饰脸型，显脸小。",
    "{collar}弧线很自然，不是硬挺硬撑那种。",
    "{collar}顺手一拉就到位，好看也好穿。",
    "{collar}做得细致，近看也不毛躁。",
    "{collar}合上精神，敞开也有味道。",
    "{collar}这块很有辨识度，但不夸张。",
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


def _core(points: list[str], material: str, category: str, style: str, budget: int,
          extra: str = "") -> str:
    """卖点 + 面料 + 品类，按长度预算逐步删减（先删第二个卖点，再删面料，再删第一个卖点）。

    extra：领型（连帽/立领/翻领…）。没有卖点、面料又被品类吸收时（针织 + 针织衫），
    以前直接退成裸品类「针织衫」；现在优先用 风格+领型+品类（慵懒连帽针织衫）。
    """
    if material and category and (material in category or (
            material in ("针织", "花纱针织") and category in KNIT_TITLE_CATEGORIES)):
        material = ""                      # 「羽绒」+「羽绒服」、「针织」+「毛衣」不重复
    # 风格类卖点（美拉德 / 工装……）只在没有工艺和花型卖点时才进标题
    craft = [point for point in points if point not in STYLE_POINTS]
    points = craft or points
    options = []
    for join_points in ("".join(points[:2]), "".join(points[:1])):
        options.append(join_points + material + category)
        options.append(join_points + category)
    if material:
        options.append(material + category)
    if style and extra:
        options.append(style + extra + category)
    if extra:
        options.append(extra + category)
    if style:
        options.append(style + category)
    # 裸品类放到最后：没有卖点/面料时，先试「风格+领型+品类」「领型+品类」「风格+品类」
    options = [option for option in options if option and option != category]
    options.append(category)
    seen = set()
    for option in options:
        if option in seen:
            continue
        seen.add(option)
        if len(option) <= budget:
            return option
    return category[:budget]


def compose_title(rng: random.Random, profile: dict, material: str, hook_pool: list[str],
                  index: int, style: str = "", base: int = 0) -> str:
    """拼标题：保证 ≤ TITLE_LIMIT 且尽量 ≥ MIN_TITLE_LEN，商品没有品类时退回老句式。"""
    category = title_category(profile)
    if not category:
        return ""
    points = selling_points(profile.get("title") or "")
    collar = str(profile.get("collar_zh") or "")
    extra = collar if collar not in ("", "常规", "长袖") else ""
    # 同一商品的几条变体按 index 轮换钩子和句式（base 每个商品随机一次），不会两条撞同一个钩子。
    # 拼出来太短（＜ MIN_TITLE_LEN）就换下一组句式/钩子再试，别拿「针织衫｜好搭」凑数。
    longest = ""
    for step in range(max(1, len(hook_pool) * len(TITLE_SHAPES))):
        shape = TITLE_SHAPES[(base + index + step) % len(TITLE_SHAPES)]
        hook = hook_pool[(base + index + step) % len(hook_pool)]
        tail = TITLE_TAILS[(base + index + step) % len(TITLE_TAILS)]
        fixed = len(shape.replace("{core}", "").replace("{hook}", hook).replace("{tail}", tail))
        core = _core(points, material, category, style, TITLE_LIMIT - fixed, extra=extra)
        title = shape.format(core=core, hook=hook, tail=tail)
        if len(title) > TITLE_LIMIT:
            title = core[:TITLE_LIMIT]
        if len(title) > len(longest):
            longest = title
        if MIN_TITLE_LEN <= len(title) <= TITLE_LIMIT:
            return title
    return longest or category[:TITLE_LIMIT]


def detail_line(rng: random.Random, profile: dict, collar: str, has_collar: bool, detail: str,
                avoid=()) -> str:
    points = [point for point in selling_points(profile.get("title") or "")
              if point not in STYLE_POINTS]      # 风格词不当「细节」写
    if points:
        point = points[0]
        if has_collar and rng.random() < 0.5:
            return _avoid_pick(rng, POINT_COLLAR_LINES, avoid, leads=POINT_LEADS,
                               collar=collar, point=point)
        return _avoid_pick(rng, POINT_LINES, avoid, leads=POINT_LEADS, point=point)
    if detail not in GENERIC_DETAILS:
        bank = DETAIL_LINES if has_collar else DETAIL_LINES_NO_COLLAR
        return _avoid_pick(rng, bank, avoid, leads=DETAIL_LEADS, collar=collar, detail=detail)
    if has_collar:
        return _avoid_pick(rng, PLAIN_COLLAR_LINES, avoid, leads=DETAIL_LEADS, collar=collar)
    return _avoid_pick(rng, PLAIN_DETAIL_LINES, avoid, leads=DETAIL_LEADS)


DETAIL_LINES = (
    "{collar}开得刚刚好，{detail}也干净，远看近看都行。",
    "细节控看{collar}：配{detail}，一点都不单调。",
    "喜欢这个{collar}，搭着{detail}，穿起来有点意思。",
    "最满意{collar}和{detail}，收得干净不拖沓。",
    "凑近看{collar}和{detail}，走线很稳，不糊弄。",
    "{collar}不压脖子，{detail}处理得也利落。",
    "{collar}弧度挺自然，{detail}这块也没敷衍。",
    "看细节：{collar}和{detail}都是齐整的。",
    "{collar}这块最容易被省，这件反而做足了。",
    "{collar}贴合颈线，{detail}也不扎眼。",
    "喜欢{collar}的处理，配{detail}很耐看。",
    "{collar}不松垮，{detail}收得也利落。",
    # 2026-12-24 扩容（12 → 22）
    "{collar}的开口大小刚好，配{detail}很自然。",
    "{collar}和{detail}都是按样衣做的，没走形。",
    "{detail}这块做得仔细，{collar}也不含糊。",
    "先看{collar}，再看{detail}，两处都齐整。",
    "{collar}没有多余的褶，{detail}也不乱。",
    "{collar}这一圈收得干净，{detail}也对得上。",
    "{detail}和{collar}搭在一起，整件更完整。",
    "{collar}边缘很平整，{detail}没偷工。",
    "实物看{collar}和{detail}，比图上还清楚。",
    "{collar}这块弧度舒服，配{detail}正好。",
)
# 标题/画像里没抓到他领型时的兜底句（别硬塞「小常规」这类怪词）
DETAIL_LINES_NO_COLLAR = (
    "细节是{detail}，收得干净，凑近看也经得起看。",
    "{detail}做得利落，不夸张但有细节。",
    "很喜欢{detail}这一处，不扎眼却耐看。",
    "走线和{detail}都整齐，翻过来看内里也不糊弄。",
    "{detail}这块最容易被敷衍，这件反而做得认真。",
    "{detail}收得干脆，衣摆贴在身上是服帖那种。",
    "看{detail}就知道不是随便做的。",
    "{detail}处理得细，近看也不毛躁。",
    "{detail}这块藏了小心思，但不花哨。",
    "{detail}做得整齐，翻过来看也舒服。",
    "细节是{detail}，近看才发现的用心。",
    "{detail}收得干净，没有多余线头。",
    # 2026-12-24 扩容（12 → 20）
    "{detail}的走线均匀，没有跳针的地方。",
    "{detail}这块不偷工，摸得到做工。",
    "{detail}收尾很利落，看着就规整。",
    "细看{detail}，比图上还清楚。",
    "{detail}是这件的加分项，不显眼但扎实。",
    "{detail}的位置摆得很正，不歪不偏。",
    "{detail}做得比同价位讲究。",
    "从{detail}能看出这牌子做衣服的态度。",
)
FIT_LINES = (
    "{fit}，微胖也能穿，{effect}。",
    "{fit}，坐着不勒，{effect}。",
    "肩线做得稳，{fit}自然垂，{effect}。",
    "{fit}，抬手弯腰都不受限，{effect}。",
    "{fit}的余量刚够，里面加一件也不挤，{effect}。",
    "一上身就是{fit}的轮廓，不堆料，{effect}。",
    # 2026-12-19 补 3 句：一个商品 8 篇时版型句不够用
    "{fit}，穿一天也不塌，{effect}。",
    "身上是{fit}的余量，藏肉又不空荡，{effect}。",
    "{fit}，坐下起身都不勒，{effect}。",
    # 2026-12-20 扩容：一个商品要 8~9 篇，版型句也得够用
    "{fit}，站着坐着都不绷，{effect}。",
    "肩线落得刚好，{fit}也撑得住，{effect}。",
    "{fit}，内搭一件也不挤，{effect}。",
    "{fit}，袖口和下摆都不堆料，{effect}。",
    "{fit}，抬手时肩线也不跟着跑，{effect}。",
    # 2026-12-24 扩容（14 → 24）
    "{fit}，坐着办公一下午也不紧绷，{effect}。",
    "{fit}的宽度刚好，不当外套也不憋，{effect}。",
    "肩背这块做得平，{fit}更顺，{effect}。",
    "{fit}，上身不压肩也不显胖，{effect}。",
    "{fit}留了一点活动量，蹲下也不顶，{effect}。",
    "从侧面看{fit}特别顺，{effect}。",
    "{fit}，配修身内搭也不显臃肿，{effect}。",
    "腰那一圈不堆，{fit}看着更清爽，{effect}。",
    "{fit}，下摆长度刚好卡在胯上，{effect}。",
    "{fit}，肩线不宽不窄，{effect}。",
)
EFFECTS = ("显瘦一圈", "比例看着更挺", "侧面很利落", "下摆不鼓包", "腰线出来了",
           "视觉上瘦半码", "遮住小肚腩",
           "轮廓更干净", "肩线不塌", "走路带风", "显得人更精神", "整体更立体",
           # 2026-12-24 扩容（12 → 22）：版型句 = FIT × EFFECT，效果词越多组合越多
           "看着比实际瘦", "身材比例被拉长", "整个人利落了", "胯部不显宽",
           "颈肩线更清爽", "上身有松弛感", "不堆料也不塌", "显得干净利索",
           "背部线条顺", "小腹不明显")
SCENE_LINES = (
    "配{lower}就是{style}那味，通勤约会都能穿。",
    "搭{lower}再踩双短靴，{style}直接到位✨",
    "日常出门配{lower}，{style}又不刻意。",
    "换{lower}也能穿，{style}一套就出门。",
    "上身清爽点，配{lower}就很有{style}感。",
    "配{lower}随手拍两张，{style}这块稳了",
    "配{lower}再加双乐福鞋，{style}很有氛围。",
    "搭{lower}出门买杯咖啡，{style}一天都好看。",
    "换一条{lower}，{style}照样成立。",
    "配{lower}上了地铁，随手一拍就{style}。",
    "搭{lower}去见朋友，{style}这点被夸了。",
    "配{lower}出门，{style}这块没踩雷。",
    # 2026-12-24 扩容（12 → 22）
    "配{lower}去上班，{style}也不显得刻意。",
    "周末配{lower}逛个街，{style}很自然。",
    "搭{lower}加双帆布鞋，{style}更日常。",
    "{lower}换成深色，{style}更沉稳。",
    "配{lower}喝杯热咖啡，{style}也在线。",
    "搭{lower}去看展，{style}这两字被夸了。",
    "上身配{lower}，{style}一点都不费劲。",
    "配{lower}坐一天办公室，{style}还在。",
    "随便搭条{lower}，{style}就出来了。",
    "配{lower}拍张照，{style}不用滤镜。",
)
# 春夏款不踩短靴；条数、顺序与 SCENE_LINES 对齐，随机序列不变
SUMMER_SCENE_LINES = (
    "配{lower}就是{style}那味，通勤约会都能穿。",
    "搭{lower}再踩双小白鞋，{style}直接到位✨",
    "日常出门配{lower}，{style}又不刻意。",
    "换{lower}也能穿，{style}一套就出门。",
    "上身清爽点，配{lower}就很有{style}感。",
    "配{lower}随手拍两张，{style}这块稳了",
    "配{lower}再加双凉鞋，{style}很有氛围。",
    "搭{lower}出门买杯冰美式，{style}一天都好看。",
    "换一条{lower}，{style}照样成立。",
    "配{lower}上了地铁，随手一拍就{style}。",
    "搭{lower}去见朋友，{style}这点被夸了。",
    "配{lower}出门，{style}这块没踩雷。",
    # 2026-12-24 扩容（12 → 22）
    "配{lower}去上班，{style}也不显得刻意。",
    "周末配{lower}逛个街，{style}很自然。",
    "搭{lower}加双帆布鞋，{style}更日常。",
    "{lower}换成浅色，{style}更清爽。",
    "配{lower}喝杯冰美式，{style}也在线。",
    "搭{lower}去看展，{style}这两字被夸了。",
    "上身配{lower}，{style}一点都不费劲。",
    "配{lower}坐一天办公室，{style}还在。",
    "随便搭条{lower}，{style}就出来了。",
    "配{lower}拍张照，{style}不用滤镜。",
)
LOWERS = ("深色半身裙", "阔腿牛仔裤", "直筒西裤", "百褶裙", "黑色打底裤", "亚麻长裤",
          "浅色直筒牛仔裤", "米色阔腿裤", "黑色半裙", "灰色半裙", "杏色直筒裤")
SEASON_TAGS = ("#秋冬穿搭", "#秋日穿搭", "#入冬搭配", "#换季穿搭")
SUMMER_TAGS = ("#春夏穿搭", "#夏日穿搭", "#换季穿搭")

TITLE_PATTERNS = (
    "{style}{category}｜{hook}",
    "{style}{category}，{hook}",
    "{hook}，{style}{category}",
    "{style}{category}：{hook}",
    "{category}｜{hook}",
    "{hook}！{style}{category}",
    "{style}{category}，真的不亏",
)
# 画像里没有品类时（标题抓不到），用不带品类的句式，避免出现「简约单品」这种怪词
TITLE_PATTERNS_NO_CAT = (
    "{hook}，细节比想的经得住看",
    "{hook}，上身比想的还合身",
    "{hook}，秋冬出门就穿它",
    "{hook}，随手一穿就立住了",
    "{hook}，越穿越顺手",
    "{hook}，配什么都不出错",
    "{hook}，细节做得很扎实",
    "{hook}，看着就很有质感",
)
# 春夏款兜底标题：不写「秋冬」；条数与 TITLE_PATTERNS_NO_CAT 对齐
TITLE_PATTERNS_NO_CAT_SUMMER = (
    "{hook}，细节比想的经得住看",
    "{hook}，上身比想的还合身",
    "{hook}，这个夏天就穿它",
    "{hook}，随手一穿就立住了",
    "{hook}，越穿越顺手",
    "{hook}，配什么都不出错",
    "{hook}，细节做得很扎实",
    "{hook}，看着就很有质感",
)
# 通用钩子里带秋冬口吻的，春夏款不用
AUTUMN_HOOKS = ("秋冬自带松弛感", "秋日衣橱必备", "一眼心动的软糯感", "软乎乎的质感谁懂")


def _pick(rng: random.Random, table: Iterable[str]) -> str:
    table = list(table)
    return table[rng.randrange(len(table))]


def _template_used(template: str, avoid: Iterable[str]) -> bool:
    """这句句式写出来的样子，在 avoid（已用过的整句）里出现过吗？

    按句式里的静态片段判断（「{fit}，微胖也能穿，{effect}。」看「，微胖也能穿，」），
    这样外面已经写过的句子不会被同款句式再写一遍。
    """
    fragments = [part for part in re.split(r"\{[^}]*\}", template) if len(part) >= 3]
    if not fragments:
        return False
    return any(fragment in line for fragment in fragments for line in avoid)


def _expand(bank: Iterable[str], fields: dict, *, leads=(), where="before", tails=()) -> list[str]:
    """把「主句 × 引导语/收尾」展开成候选整句（2026-12-24）。

    撞句体检（tools/_copy_pool_audit.py）显示：40 个真实商品 × 6 篇 = 960 句里，
    28% 的句子被多个商品共用 —— 因为单个池子只有 10~14 条模板，同材质商品必然挤在一起。
    把句子写成两级：池子（主句）× 引导/收尾池 → 说法数一下子上一个数量级。
    """
    out = []
    lead_pool = list(leads) or [""]
    tail_pool = list(tails) or [""]
    for line in bank:
        text = line.format(**fields)
        for lead in lead_pool:
            piece = f"{lead}{text}" if where == "before" else f"{text}{lead}"
            for tail in tail_pool:
                # 收尾只能接在「逗号结尾」的半句后面（「…贴身穿不扎，」+「这点很加分。」）
                if tail and not piece.rstrip().endswith(("，", ",", "：", ":")):
                    continue
                out.append(f"{piece}{tail}")
    return out


def _avoid_pick(rng: random.Random, bank: Iterable[str], avoid, *, leads=(), where="before",
                tails=(), **fields) -> str:
    """从池子里挑一句还没被用过的（全都撞过了才随机挑），拼好字段再返回。

    2026-12-19：只重写几篇时，别的篇（已发布）用过的句子要避开——原来只有
    版型句和场景句走「避开」，面料句和细节句纯随机，8 篇同一个商品必然撞句。
    2026-12-24：bank 可以是「主句池」，leads/tails 再乘一层（见 _expand）。
    """
    avoid = {str(line) for line in (avoid or ()) if str(line).strip()}
    rendered = _expand(bank, fields, leads=leads, where=where, tails=tails)
    if not rendered:
        return ""
    options = [text for text in rendered if text not in avoid] or rendered
    return _pick(rng, options)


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
    # 小红书那边话题多一点更像平台内容；光合最多 10 个，取 5 个
    tags.append(_pick(random.Random(len(tags) + 7), ("#穿搭分享", "#OOTD", "#今日穿搭", "#日常时髦")))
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
    return out[:5]


def write(profile: dict, scenes: Iterable[dict] = (), count: int = 3, seed: str = "",
          avoid_lines: Iterable[str] = (), avoid_titles: Iterable[str] = ()) -> list[dict]:
    """生成 count 条 {title, body, topics} 文案变体（逐条换词，避免撞句）。

    同一次写入里，各篇尽量不再共用同一句（`used_lines`）：以前 4 篇共用 4 条池子，
    两篇会一字不差地撞「细节比路人款高级一档」那种句子，读起来像模板批量生成。
    avoid_lines / avoid_titles（2026-12-19 加）：外面已经用过的句子和标题也避开——
    只重写其中几篇时（rewrite_copy），别的篇是旧稿，不传进来就会撞。
    """
    count = max(1, int(count))
    used_lines: set[str] = {str(line) for line in (avoid_lines or ()) if str(line).strip()}
    used_templates: set[str] = set()

    template_blocked: dict[str, bool] = {}

    def _blocked(template):
        """这句式写出来过吗（结果缓存：avoid 可能有上千行，别每个候选都扫一遍）。"""
        if template not in template_blocked:
            template_blocked[template] = _template_used(template, used_lines)
        return template_blocked[template]

    def pick_line(bank, rng):
        """从池子里挑一条还没用过的句式（都用过了再随机）。

        外面已经写好的句子（avoid_lines，比如已发布的旧稿）用过同一个句式时也让开：
        8 篇同一个商品，「一上身就是…的轮廓，不堆料…」这种句子撞了很显眼。
        """
        fresh = [line for line in bank if line not in used_templates]
        options = [line for line in fresh if not _blocked(line)] or fresh or list(bank)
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
    # 2026-12-20：钩子也要跟品类对得上 —— 外套商品配「套外套也不挤」很怪（外套套外套？），
    # 裤/裙商品配「领口不松垮」也是穿不上的说法，直接把它们从这一批的钩子池里去掉。
    is_outer = any(word in str(profile.get("title") or "") or word == category
                   for word in ("羽绒服", "棉服", "大衣", "外套", "夹克", "风衣", "派克", "马甲"))
    if is_outer:
        hooks = [h for h in hooks if "套外套" not in h and "叠穿" not in h] or hooks
    if category in BOTTOM_CATEGORIES:
        hooks = [h for h in hooks if "领口" not in h and "肩线" not in h] or hooks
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
    used_titles = {str(title) for title in (avoid_titles or ()) if str(title).strip()}
    title_base = rng.randrange(97)
    for index in range(count):
        hook = hooks[index % len(hooks)] if index < len(hooks) else rng.choice(hooks)
        title = ""
        # 一个商品 8 篇：标题别撞（原来是 4 次重试，钩子池小的时候还会撞一次）
        for _attempt in range(8):
            title = compose_title(rng, profile, material, short_hooks + hooks[:3],
                                  index + _attempt * count + index * len(TITLE_SHAPES),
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
                second = (_avoid_pick(rng, BOTTOM_PLAIN_LINES, used_lines) if detail in GENERIC_DETAILS + ("走线",)
                          else _avoid_pick(rng, detail_bank, used_lines, collar=collar, detail=detail))
                points = selling_points(profile.get("title") or "")
                if points and rng.random() < 0.6:
                    second = _avoid_pick(rng, POINT_LINES, used_lines, point=points[0])
            else:
                second = detail_line(rng, profile, collar, has_collar, detail, used_lines)
            lines = [
                material_line(rng, profile, material, used_lines),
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
