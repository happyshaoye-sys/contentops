"""本地场景规划器：替代素材大师的 `/api/buyer-show/scene-plan`。

素材大师的做法（实测反推）：
  1. 先出「商品画像」：features(英文材质+品类+细节)、wearer(人群)、is_intimate、for_children；
  2. 再按 4~5 个轴组合出 N 条场景：location / action / camera / light（模特款多一个 person）；
  3. 每条给中文描述 + 英文描述（英文才是喂给生图模型的）+ axes 明细；
  4. 用户给的 prompts 会被当成 location 锚点，其余轴仍然轮换。

本实现与它的差别：
  - 画像只用商品标题（不依赖图像理解）；
  - 每个轴都是**中英成对**，中英句子各自独立生成，避免中英混写；
  - 同一批次内 location 不重复，axes 与句子措辞严格一致（素材大师自己会不一致）。

对外入口：plan(profile, count, style, prompts, seed) -> {"scenes":[...], "product":{...}}
"""

from __future__ import annotations

import hashlib
import random
import re
from typing import Iterable

# ----------------------------------------------------------------- 商品画像词表
# (标题里出现的关键词, 中文名, 英文名) —— 越靠前优先级越高
CATEGORIES = (
    ("针织开衫", "针织开衫", "knit cardigan"),
    ("开衫", "开衫", "cardigan"),
    ("毛衣", "毛衣", "sweater"),
    ("羊毛衫", "羊毛衫", "wool sweater"),
    ("针织衫", "针织衫", "knit top"),
    ("卫衣", "卫衣", "hoodie"),
    ("羽绒服", "羽绒服", "down jacket"),
    ("棉服", "棉服", "padded jacket"),
    ("大衣", "大衣", "wool coat"),
    ("外套", "外套", "jacket"),
    ("马甲", "马甲", "vest"),
    ("连衣裙", "连衣裙", "dress"),
    ("半身裙", "半身裙", "midi skirt"),
    ("裤", "长裤", "trousers"),
    ("衬衫", "衬衫", "shirt"),
    ("T恤", "T恤", "t-shirt"),
    ("套装", "套装", "two-piece set"),
    ("包", "手提包", "handbag"),
    ("鞋", "鞋", "shoes"),
)
MATERIALS = (
    ("花纱", "花纱针织", "heathered knit"),
    ("针织", "针织", "knit"),
    ("毛绒", "毛绒", "fuzzy fleece"),
    ("羊绒", "羊绒", "cashmere"),
    ("羊毛", "羊毛", "wool"),
    ("棉", "棉质", "cotton"),
    ("麻", "亚麻", "linen"),
    ("真丝", "真丝", "silk"),
    ("雪纺", "雪纺", "chiffon"),
    ("牛仔", "牛仔", "denim"),
    ("皮革", "皮革", "leather"),
    ("抓绒", "抓绒", "sherpa"),
    ("混纺", "混纺", "blended"),
)
COLLARS = (
    ("翻领", "翻领", "spread collar"),
    ("高领", "高领", "turtleneck"),
    ("半高领", "半高领", "mock neck"),
    ("V领", "V领", "v-neck"),
    ("圆领", "圆领", "crew neck"),
    ("立领", "立领", "stand collar"),
    ("连帽", "连帽", "hooded"),
    ("方领", "方领", "square neck"),
    ("一字领", "一字领", "boat neck"),
)
FITS = (
    ("宽松", "宽松版型", "relaxed fit"),
    ("oversize", "oversize 版型", "oversized cut"),
    ("直筒", "直筒版型", "straight cut"),
    ("修身", "修身版型", "slim fit"),
    ("收腰", "收腰版型", "waist-defining cut"),
    ("A字", "A 字版型", "a-line cut"),
)
STYLES = (
    ("美拉德", "美拉德色系", "caramel-toned palette"),
    ("法式", "法式复古", "french retro"),
    ("复古", "复古", "retro"),
    ("简约", "简约", "minimalist"),
    ("通勤", "通勤", "office-ready"),
    ("甜美", "甜美", "sweet"),
    ("韩版", "韩系", "korean casual"),
    ("学院", "学院", "preppy"),
    ("运动", "运动", "sporty"),
    ("度假", "度假", "resort"),
    ("慵懒", "慵懒", "laid-back"),
)
PATTERNS = (
    ("撞色", "撞色", "color-blocked"),
    ("条纹", "条纹", "striped"),
    ("格纹", "格纹", "checked"),
    ("碎花", "碎花", "floral"),
    ("提花", "提花", "jacquard"),
    ("纯色", "纯色", "solid"),
    ("拼接", "拼接", "paneled"),
)
DETAILS = (
    ("纽扣", "排扣", "button front"),
    ("拉链", "拉链门襟", "zip front"),
    ("系带", "系带", "tie waist"),
    ("口袋", "口袋", "patch pockets"),
    ("荷叶边", "荷叶边", "ruffled trim"),
    ("开衩", "开衩", "side slits"),
    ("长袖", "长袖", "long sleeves"),
)

# ----------------------------------------------------------------- 场景轴词表（中英成对）
# location: (中文状语, 英文状语) —— 英文以介词开头，句子直接拼接
LOCATIONS_PRODUCT = (
    ("公园木质长椅上", "on a wooden park bench"),
    ("浅灰色料理台上", "on a light-grey kitchen counter"),
    ("衣帽间挂杆上", "on the rail of a walk-in closet"),
    ("飘窗木格子上", "on a wooden window grid"),
    ("麻布沙发垫上", "on a linen sofa cushion"),
    ("藤编矮几上", "on a rattan side table"),
    ("琴叶榕旁的地板上", "on the floor beside a fiddle-leaf fig"),
    ("窗台石面上", "on a windowsill slab"),
    ("楼梯转角处", "at a stair landing corner"),
    ("洗衣房收纳台", "on a laundry room shelf"),
    ("开放式书架格子里", "in an open bookshelf cubby"),
    ("水泥质感台面上", "on a concrete-textured surface"),
    ("阳台木架上", "on a wooden balcony rack"),
    ("素色床头柜上", "on a plain bedside cabinet"),
    ("玄关置物架旁", "on an entryway shelf"),
    ("飘窗坐垫上", "on a bay-window cushion"),
    ("木质餐桌一角", "on the corner of a wooden dining table"),
    ("浅色地毯上", "on a light-colored rug"),
    ("布艺沙发扶手上", "over the arm of a fabric sofa"),
    ("衣柜隔板旁", "beside a wardrobe shelf"),
    ("书桌旁的椅背", "over a chair back by the desk"),
    ("浴室置物椅上", "on a bathroom stool"),
    ("露营折叠桌上", "on a camping table"),
    ("厨房石英石台面上", "on a quartz kitchen counter"),
    ("庭院木矮凳上", "on a rustic courtyard stool"),
    ("铺着纯棉被褥的床上", "across a soft cotton quilt on the bed"),
    ("原木斗柜台面上", "on a light-oak chest of drawers"),
)
# 道具库：给场景一点生活痕迹（素材大师的句子都有「旁边放着…」这种锚点）
PROPS = (
    ("一只白瓷水杯", "a simple porcelain mug"),
    ("一叠旧杂志", "a small stack of magazines"),
    ("一小束干花", "a bunch of dried flowers"),
    ("一只草编收纳篮", "a woven storage basket"),
    ("一方亚麻布巾", "a folded linen cloth"),
    ("一只木质衣架", "a wooden hanger"),
    ("一杯冰美式", "a glass of iced americano"),
    ("一只牛皮纸袋", "a paper shopping bag"),
    ("两团毛线", "two balls of yarn"),
    ("一只藤编托盘", "a rattan tray"),
    ("一把木质发梳", "a wooden comb"),
    ("一本翻开的书", "an open book"),
)
LOCATIONS_MODEL = (
    ("公寓阳台", "on an apartment balcony"),
    ("老居民楼楼道口", "at the entrance of an old residential building"),
    ("城市天桥护栏边", "by the railing of a city footbridge"),
    ("写字楼一层大堂", "in a downtown office tower lobby"),
    ("社区花园石板路", "on the stone path of a community garden"),
    ("沿街橱窗前", "in front of a street shop window"),
    ("艺术展白色展厅", "inside a white-walled art gallery"),
    ("露台绿植旁", "beside the plants on a rooftop terrace"),
    ("菜市场门口", "outside a morning food market"),
    ("地铁车厢里", "inside a subway car"),
    ("江边步道栏杆旁", "along a riverside walkway"),
    ("面包店靠窗位", "at the window seat of a bakery"),
    ("电影院休息区", "in a cinema lounge"),
    ("小区快递柜旁", "beside the parcel lockers in a compound"),
    ("咖啡店靠墙长桌", "at a long communal table in a cafe"),
    ("小区广场石凳旁", "beside a bench in a community square"),
    ("居民街区", "on a residential street"),
    ("地铁站出入口旁", "near a busy subway entrance"),
    ("卧室窗边", "by a bedroom window"),
    ("街边咖啡店门口", "outside a streetfront coffee shop"),
    ("图书馆书架前", "in front of the library shelves"),
    ("公园长椅旁", "beside a bench in the park"),
    ("商场扶梯旁", "beside an escalator in a mall"),
    ("电梯间里", "inside a small elevator"),
    ("便利店门口", "outside a convenience store"),
    ("校园长廊", "along a campus corridor"),
)
ACTIONS_PRODUCT = (
    ("平铺展开", "lies neatly spread out"),
    ("自然折叠", "is folded naturally"),
    ("斜放展示", "is laid out at a slight angle"),
    ("局部展开", "is unfolded just enough to show the cut"),
    ("叠放整齐", "rests in a tidy stack"),
    ("袖子自然收拢", "is arranged with the sleeves loosely gathered"),
    ("衣襟自然垂落", "hangs with the front placket falling naturally"),
    ("半展开成扇形", "is fanned open like a display"),
    # 2026-12-03 扩容：原来只有 8 条，80 篇里每个动作重复 10 次
    ("挂在衣架上垂着", "hangs from a hanger"),
    ("搭在扶手边沿", "is draped over an armrest"),
    ("卷起一角露出内里", "is rolled at one corner to show the lining"),
    ("堆成一团随意压着", "is bunched up loosely"),
    ("被一只手轻轻提起", "is lifted slightly by one hand"),
    ("立起来靠着墙", "stands upright leaning against the wall"),
    ("正面朝上摊平", "lies face-up and flat"),
    ("从袋子里露出一截", "peeks out of a bag"),
    ("对折后搭在矮几上", "is folded in half over a side table"),
    ("和配件一起摆成一组", "is arranged as a small group with accessories"),
    ("垂在椅背外侧", "hangs over the outside of a chair back"),
    ("细节部位朝向镜头", "is turned so the detailed part faces the camera"),
)
ACTIONS_MODEL = (
    ("转身望向窗外", "turns toward the window"),
    ("抬手整理帽子", "reaches up to touch her hat"),
    ("低头回消息", "looks down to answer a text"),
    ("抱着手臂站着", "stands with her arms loosely folded"),
    ("撩起一缕头发", "tucks a strand of hair behind one ear"),
    ("边走边回头", "walks on while glancing back"),
    ("在台阶上坐下", "takes a seat on the steps"),
    ("靠着栏杆远望", "leans on the railing and looks out"),
    ("蹲下系鞋带", "crouches to tie a shoelace"),
    ("捧着咖啡杯", "holds a takeaway coffee with both hands"),
    ("对镜整理衣摆", "checks the hem in a mirror"),
    ("伸懒腰转身", "stretches and turns around"),
    ("坐下整理衣襟", "sits down and adjusts the front placket"),
    ("迈步出门", "steps out for the day"),
    ("短暂停留", "pauses for a moment"),
    ("回眸看镜头", "looks back over one shoulder"),
    ("落座户外椅", "settles into an outdoor chair"),
    ("低头翻书", "flips through a book"),
    ("侧身靠着墙", "leans against the wall"),
    ("拎着纸袋走出", "walks out with a paper bag"),
    # 2026-12-03：室内动作原来只有 3 条，和"室内光线"配对后重复度飙到 15×
    ("对着镜子转身", "turns in front of the mirror"),
    ("把外套搭在手臂上", "drapes the jacket over one arm"),
    ("坐在窗台上看手机", "sits on the windowsill scrolling her phone"),
    ("整理衣架上的外套", "tidies the coat on the rack"),
    ("靠着柜台看手机", "leans on the counter checking her phone"),
    ("把袖子往上推了推", "pushes her sleeves up"),
)
# 时段/天气修饰：接在地点后面，让同一地点在不同篇里也不一样
LOCATION_MODIFIERS = (
    ("清早时分", "in the early morning"),
    ("周末午后", "on a weekend afternoon"),
    ("下班之后", "after work hours"),
    ("刚下过小雨", "just after a light rain"),
    ("傍晚时分", "at dusk"),
    ("早春时节", "in early spring"),
    ("起风的下午", "on a breezy afternoon"),
    ("临近节日", "around the holidays"),
)

CAMERAS = (
    ("正面平视", "straight-on eye-level shot"),
    ("过肩视角", "over-the-shoulder angle"),
    ("贴地从下往上", "low ground-level upward shot"),
    ("斜 45° 半身", "three-quarter half-body angle"),
    ("长焦压缩背景", "long-lens shot with compressed background"),
    ("手持轻微倾斜", "slightly tilted handheld frame"),
    ("微俯近景", "close-up from slightly above"),
    ("微距质感特写", "macro close-up of the material"),
    ("侧面平视", "side-on eye-level shot"),
    ("侧向中景", "medium shot from the side"),
    ("半身平视", "half-body eye-level shot"),
    ("低角度斜侧半身", "low oblique half-body shot"),
    ("手臂长度随手拍", "casual arm-length handheld shot"),
    ("俯拍平铺", "flat-lay shot from above"),
    ("全身平视", "full-body eye-level shot"),
    ("镜面自拍视角", "mirror selfie angle"),
    # 2026-12-03 扩容：近景只有 2 个机位时，20 条近景必然各重复 10 次
    ("领口与门襟特写", "close-up of the collar and placket"),
    ("袖口与下摆特写", "close-up of the cuff and hem"),
    ("面料纹理贴面特写", "skin-close shot of the fabric texture"),
)
LIGHTS = (
    ("正午明亮树荫光", "bright midday light filtered through leaves"),
    ("玻璃反射的斑驳光", "dappled light bounced off glass"),
    ("黄昏金色侧光", "golden hour side light"),
    ("室内冷白日光灯", "cool white fluorescent indoor light"),
    ("阴雨天的灰调光", "flat grey light of a rainy day"),
    ("台灯与窗光混合光", "mixed desk-lamp and window light"),
    ("阴天漫射光", "soft overcast diffuse light"),
    ("清晨柔和日光", "soft morning daylight"),
    ("温暖午后阳光", "warm late-afternoon sunlight"),
    ("暮色温柔光影", "gentle twilight light"),
    ("室内暖黄灯光", "warm indoor tungsten light"),
    ("上午柔光", "gentle mid-morning light"),
    ("傍晚逆光", "backlight at dusk"),
    ("柔和顶光", "soft overhead light"),
    ("霓虹夜光", "neon night light"),
    # 2026-12-03：室内光原来只有 4 条，和"室内地点"配对后一批里重复十几遍
    ("窗边漫射的室内白光", "diffused indoor daylight by the window"),
    ("柜台上的暖色射灯", "warm spotlights over the counter"),
    ("镜前灯的均匀白光", "even vanity mirror light"),
    ("顶灯与柜下灯带的混合光", "ceiling light mixed with under-cabinet strips"),
    ("落地灯的单点暖光", "a single warm pool from a floor lamp"),
    ("玻璃起雾的室内散射光", "indoor light through fogged-up glass"),
    ("空调房里冷白灯的清晰光", "crisp light under cool air-conditioner tubes"),
)
DETAIL_CLAUSES = (    ("细腻的纱线纹理与门襟细节", "the fine yarn texture and placket detail"),
    ("蓬松的绒感与领口走线", "the fluffy surface and collar stitching"),
    ("利落的剪裁与暗色纽扣", "the clean cut and dark buttons"),
    ("清晰的织纹与袖口收边", "the visible weave and finished cuffs"),
    ("柔和的垂坠感与面料光泽", "the soft drape and fabric sheen"),
    ("整齐的缝线与口袋位置", "the even stitching and pocket placement"),
)
PERSONS = (
    ("苗条", "短直发", "简约", "slim build", "short straight hair", "minimalist"),
    ("娇小", "波波头", "干净", "petite build", "a neat bob haircut", "clean-cut"),
    ("匀称", "长发", "随性", "average build", "long hair", "easygoing"),
    ("高挑", "利落短发", "干练", "tall build", "a short crop", "polished"),
    ("微胖", "齐肩卷发", "亲和", "curvy build", "shoulder-length waves", "friendly"),
    ("纤细", "低马尾", "温柔", "slender build", "a low ponytail", "gentle"),
)
# 用户 prompts 里的常见地点 → 英文状语
PROMPT_PLACES = {
    "卧室窗边": "by a bedroom window", "卧室": "in a bedroom", "客厅": "in a living room",
    "阳台": "on a balcony", "浴室": "in a bathroom", "厨房": "in a kitchen",
    "玄关": "in an entryway", "衣柜": "in front of a wardrobe", "飘窗": "on a bay window seat",
    "沙发": "on a sofa", "床上": "on the bed", "地毯": "on a rug", "书桌": "at a desk",
    "咖啡店": "outside a streetfront coffee shop", "咖啡馆": "outside a streetfront cafe",
    "便利店": "outside a convenience store", "街头": "on a city street",
    "街边": "on a residential street", "地铁": "near a subway entrance",
    "公园": "in a park", "图书馆": "in a library", "校园": "along a campus corridor",
    "商场": "in a mall", "电梯": "inside an elevator", "门口": "at a doorway",
    "窗边": "by the window", "户外": "outdoors", "露营": "at a campsite",
    "健身房": "in a gym", "办公室": "in an office", "教室": "in a classroom",
    "楼梯": "on a staircase", "走廊": "in a hallway",
}


def _pick(table, title: str):
    for row in table:
        if row[0] in title:
            return row
    return None


JUNK_TITLE_MARKS = ("用户评价", "评价", "买家秀", "问大家", "详情", "参数", "规格")


def title_ok(title: str) -> bool:
    """判断素材库里拿到的标题是不是真的商品名（有些商品存成了「用户评价·100+」）。"""
    text = str(title or "").strip()
    if len(text) < 8:
        return False
    if any(mark in text for mark in JUNK_TITLE_MARKS):
        return False
    return any(row[0] in text for row in CATEGORIES + MATERIALS + COLLARS + STYLES)


def profile_from_title(title: str, wearer: str = "women") -> dict:
    """只用商品标题做画像（不依赖图像理解）。"""
    text = str(title or "")
    category = _pick(CATEGORIES, text)
    material = _pick(MATERIALS, text)
    collar = _pick(COLLARS, text)
    fit = _pick(FITS, text)
    style = _pick(STYLES, text)
    pattern = _pick(PATTERNS, text)
    detail = _pick(DETAILS, text)
    if detail and detail[0] in ("长袖", "开衩"):
        # 袖长/开衩当「细节」太弱，退回兜底细节
        detail = None

    category_zh = category[1] if category else "单品"
    category_en = category[2] if category else "item"
    zh_bits = [row[1] for row in (pattern, style, material, fit, collar) if row]
    en_bits = [row[2] for row in (pattern, style, material, fit, collar) if row]
    features_en = " ".join(en_bits + [category_en]).strip()
    if detail:
        features_en += f" with {detail[2]}"
    features_zh = "".join(zh_bits) + category_zh if zh_bits else category_zh
    # 句子里的短名：材质+品类，太长的主体句会显得像参数播报
    short_zh = ((material[1] if material else "") + category_zh) or category_zh
    short_en = " ".join([row for row in [
        (material[2] if material else ""), category_en] if row])
    return {
        "title": text,
        "category_zh": category_zh,
        "category_en": category_en,
        "features_zh": features_zh,
        "features_en": features_en,
        "short_zh": short_zh,
        "short_en": short_en,
        "collar_zh": collar[1] if collar else "",
        "collar_en": collar[2] if collar else "",
        "fit_zh": fit[1] if fit else "",
        "fit_en": fit[2] if fit else "",
        "material_zh": material[1] if material else "",
        "material_en": material[2] if material else "",
        "style_zh": style[1] if style else "",
        "style_en": style[2] if style else "",
        "pattern_zh": pattern[1] if pattern else "",
        "pattern_en": pattern[2] if pattern else "",
        "wearer": wearer or "women",
        "is_intimate": False,
        "for_children": "童" in text,
        "detail_zh": detail[1] if detail else "门襟与走线",
        "detail_en": detail[2] if detail else "front placket and stitching",
    }


def _seed(*parts) -> random.Random:
    key = "|".join(str(part) for part in parts)
    return random.Random(int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:12], 16))


# ----------------------------------------------------------------- 季节推断
WINTER_WORDS = ("羽绒", "棉服", "加厚", "加绒", "抓绒", "羊羔绒", "毛呢", "大衣", "冬季", "秋冬", "冬")
SUMMER_WORDS = ("短袖", "雪纺", "真丝", "吊带", "夏季", "夏", "薄款", "冰丝", "清凉")


def season_of(title: str = "", when=None, default: str = "") -> str:
    """按批次日期定季节，再用标题里的厚薄词修正（12 月拍雪纺也要按冬季处理）。

    when 传 datetime/日期字符串都行；拿不到就用当前时间。
    """
    from datetime import datetime

    month = None
    if when is not None:
        try:
            month = int(str(getattr(when, "month", "") or str(when)[5:7]))
        except (TypeError, ValueError):
            month = None
    if not month:
        month = datetime.now().month
    if month in (12, 1, 2):
        season = "winter"
    elif month in (3, 4, 5):
        season = "spring"
    elif month in (6, 7, 8):
        season = "summer"
    else:
        season = "autumn"
    text = str(title or "")
    if any(word in text for word in WINTER_WORDS) and month in (10, 11, 12, 1, 2, 3):
        season = "winter"
    elif any(word in text for word in SUMMER_WORDS) and month in (5, 6, 7, 8, 9):
        season = "summer"
    return season or default or "autumn"


def _camera_pool(kind: str, style: str = ""):
    """按机位距离取候选，并排掉跟拍摄风格不搭的机位。

    「俯拍平铺」是静物机位，放在人物款上会变成拍地板；「镜面自拍视角」是人物机位，
    放在静物平铺款上不成立。这类硬冲突以前没人管，会直接喂给模型。
    """
    banned = {"model": {"俯拍平铺"}, "product": {"镜面自拍视角"}}.get(str(style), set())
    rows = [row for row in CAMERAS
            if CAMERA_KIND.get(row[0], "mid") == kind and row[0] not in banned]
    return rows or [row for row in CAMERAS if CAMERA_KIND.get(row[0], "mid") == kind] or list(CAMERAS)


INDOOR_MARKS = ("室内", "展厅", "大堂", "车厢", "图书馆", "商场", "电梯", "店", "室", "房",
                "厨房", "玄关", "衣帽间", "餐厅")
# 明确在户外的地点：靠关键词猜不准（"街边咖啡店门口" 含"咖啡"，但它明明在门外），
# 所以人物/静物两套地点表各列一份户外清单，其余的按室内处理。
OUTDOOR_LOCATIONS = {
    # 人物款
    "公寓阳台", "老居民楼楼道口", "城市天桥护栏边", "社区花园石板路", "沿街橱窗前",
    "露台绿植旁", "菜市场门口", "江边步道栏杆旁", "小区快递柜旁", "小区广场石凳旁",
    "居民街区", "地铁站出入口旁", "街边咖啡店门口", "公园长椅旁", "便利店门口",
    # 静物款
    "公园木质长椅上", "阳台木架上", "露营折叠桌上", "庭院木矮凳上",
}
INDOOR_LOCATION_WORDS = ("展厅", "大堂", "车厢", "图书馆", "商场", "电梯", "面包店", "便利店",
                         "咖啡", "菜市场", "影院", "长廊", "楼里", "室内", "房", "馆", "店里")
# 明写着"室内"的光线 / 明写着户外的动作：配错会出现「楼道口 + 室内暖黄灯」
INDOOR_LIGHTS = {
    "室内冷白日光灯", "室内暖黄灯光", "台灯与窗光混合光", "室内暖气暖黄灯映着窗外冷调",
    "窗边漫射的室内白光", "柜台上的暖色射灯", "镜前灯的均匀白光", "顶灯与柜下灯带的混合光",
    "落地灯的单点暖光", "玻璃起雾的室内散射光", "空调房里冷白灯的清晰光",
}
OUTDOOR_ACTION_WORDS = ("户外", "迈步出门", "拎着纸袋走出", "靠着栏杆远望", "蹲下系鞋带")
INDOOR_ACTION_WORDS = ("对镜", "望向窗外", "坐下整理衣襟", "柜台", "窗台", "衣架",
                       "坐在窗台", "把袖子往上推")
# 静物款的动作本来就没有室内外属性，别硬套
PLACE_NEUTRAL_ACTIONS = ("平铺", "折叠", "斜放", "展开", "叠放", "袖子", "衣襟", "挂着",
                         "搭在", "卷起", "堆成", "提起", "立起来", "摊平", "露出", "对折",
                         "垂在", "朝向镜头")


def _is_indoor(location_zh: str) -> bool:
    text = str(location_zh)
    if text in OUTDOOR_LOCATIONS:
        return False
    if any(word in text for word in INDOOR_LOCATION_WORDS):
        return True
    return text not in OUTDOOR_LOCATIONS


def _action_fits(action_zh: str, indoor: bool) -> bool:
    text = str(action_zh)
    if any(word in text for word in PLACE_NEUTRAL_ACTIONS):
        return True
    if any(word in text for word in OUTDOOR_ACTION_WORDS):
        return not indoor
    if any(word in text for word in INDOOR_ACTION_WORDS):
        return indoor
    return True


def _light_fits(light_zh: str, indoor: bool) -> bool:
    return (str(light_zh) in INDOOR_LIGHTS) == indoor


def _mark_for(season: str, location_zh: str, index: int):
    """按「室内 / 室外」挑当季生活痕迹，避免出现「地铁车厢里…光秃的行道树」。"""
    marks = list(SEASON_MARKS.get(season) or ())
    if not marks:
        return None
    indoor = _is_indoor(location_zh)
    indoor_set = [row for row in marks
                  if any(word in row[0] for word in INDOOR_MARKS) or "暖气" in row[0]]
    outdoor_set = [row for row in marks if row not in indoor_set]
    pool = indoor_set if indoor else outdoor_set
    pool = pool or marks
    return pool[index % len(pool)]


def batch_axes(total: int, count: int = 4, style: str = "model", season: str = "winter",
               seed: str = "") -> list[dict]:
    """**整批一次性排好所有场景轴**（洗牌 + 组合去重 + 同款机位有远有近）。

    以前每个轴都是 `index % 表长`，而每个商品的 offset 步长正好等于 count：
    `gcd(4, 8) = 4` → 第 0/2/4/6… 个商品的 4 条动作、天气修饰完全同组，
    这不是巧合而是写死的周期碰撞。这里改成：
      1. 每个轴先用批次种子洗牌（批次之间、重启之间都可复现）；
      2. 按全局序号取，且 (地点, 动作) 组合全批不重复；
      3. 同款第 1 篇必是全身/环境机位、最后一篇必是近景细节，中间用中景。
    返回长度 total 的轴列表，商品 k 取 `[k*count : (k+1)*count]` 这一段。
    """
    total = max(1, int(total))
    count = max(1, int(count))
    rng = _seed("axes", seed, style, season, total, count)
    locations = list(LOCATIONS_MODEL if str(style) == "model" else LOCATIONS_PRODUCT)
    actions = list(ACTIONS_MODEL if str(style) == "model" else ACTIONS_PRODUCT)
    wide, close, mid = (_camera_pool("wide", style), _camera_pool("close", style),
                        _camera_pool("mid", style))
    # 季节专用光线排前面：保证一个商品 4 篇里至少 2 篇是当季天色
    lights = list(SEASON_LIGHTS.get(season) or SEASON_LIGHTS["autumn"]) + list(LIGHTS)
    persons = tuple(PERSONS) + tuple(PERSONS_EXTRA)
    marks = list(SEASON_MARKS.get(season) or ())
    for pool in (locations, actions, wide, close, mid, lights):
        rng.shuffle(pool)
    persons = list(persons)
    rng.shuffle(persons)
    rng.shuffle(marks)
    out = []
    used_pairs = set()
    for index in range(total):
        slot = index % count
        if slot == 0:  # 每换一个商品，重置"同款内不许重复"的记录
            slot_actions, slot_lights = set(), set()
            camera = wide[(index // count) % len(wide)]
        elif count >= 3 and slot == count - 1:
            camera = close[(index // count) % len(close)]
        else:
            camera = mid[(index + index // count) % len(mid)]
        location = action = None
        # 两轮：先要求「(地点,动作) 全批唯一」且「同款内动作不重复」，
        # 排不满再放宽成只要求全批唯一（池子小的时候才会走到第二轮）。
        for strict in (True, False):
            for attempt in range(len(locations) * len(actions)):
                candidate_loc = locations[(index + attempt * 7) % len(locations)]
                candidate_indoor = _is_indoor(candidate_loc[0])
                pool = [row for row in actions
                        if _action_fits(row[0], candidate_indoor)] or actions
                # 注意步长：这里必须是 1。用 `index * 3` 这类步长时，步长与池长的
                # 最大公约数会把可选值压缩成 池长/gcd 个（26 条动作配步长 3 只剩 7 个），
                # 这正是原来"动作重复"的同一个坑。
                candidate_act = pool[(index + attempt) % len(pool)]
                if (candidate_loc[0], candidate_act[0]) in used_pairs:
                    continue
                if strict and candidate_act[0] in slot_actions:
                    continue
                location, action = candidate_loc, candidate_act
                used_pairs.add((candidate_loc[0], candidate_act[0]))
                break
            if location is not None:
                break
        if location is None:  # 组合用尽的极端情况：退回顺序取
            location = locations[index % len(locations)]
            action = actions[(index * 3) % len(actions)]
        slot_actions.add(action[0])
        location_indoor = _is_indoor(location[0])
        light_pool = [row for row in lights if _light_fits(row[0], location_indoor)] or lights
        # 同款内光线也不许重复：从旋转后的池子里挑第一个没用过的
        shift = index % len(light_pool)
        rotated = light_pool[shift:] + light_pool[:shift]
        light = next((row for row in rotated if row[0] not in slot_lights), rotated[0])
        slot_lights.add(light[0])
        out.append({
            "location_zh": location[0], "location_en": location[1],
            "action_zh": action[0], "action_en": action[1],
            "camera_zh": camera[0], "camera_en": camera[1],
            "light_zh": light[0], "light_en": light[1],
            "person": persons[index % len(persons)] if str(style) == "model" else None,
            # 人物款才加"当季生活痕迹"（裹外套/哈气）；静物平铺加了会出人物
            "mark": (_mark_for(season, location[0], index)
                     if str(style) == "model" else None),
            "season": season,
            "shot": CAMERA_KIND.get(camera[0], "mid"),
        })
    return out


def brief(axes: dict, profile: dict, style: str = "model") -> str:
    """把轴拼成一句**中文场景简述**，交给素材大师当 prompts 用。

    素材大师的 `prompts[篇]` 就是场景锚点：以前我们只在用户手填时才传，
    所以 20 个商品各自独立规划，最后撞成 5 种光线 / 17 个地点。
    现在整批轴在本地排好，用中文简述喂进去，多样性就由中台兜住了。
    """
    season = str(axes.get("season") or "")
    light = str(axes.get("light_zh") or "")
    place = str(axes.get("location_zh") or "")
    camera = str(axes.get("camera_zh") or "")
    mark = axes.get("mark")
    mark_zh = str(mark[0]) if mark else ""
    season_zh = SEASON_ZH_PREFIX.get(season, "")
    # 光线本身已经写了「冬日/盛夏」就别再加季节前缀，否则变成"冬天冬日暮光"
    light_has_season = any(word in light for word in ("冬", "春", "夏", "秋"))
    if str(style) == "model":
        person = axes.get("person") or ("匀称", "长发", "随性", "", "", "")
        body = f"一位{person[1]}、{person[2]}风格的年轻女性{axes.get('action_zh') or ''}"
    else:
        body = f"{profile.get('short_zh') or '单品'}{axes.get('action_zh') or ''}"
    head = light if light_has_season or not season_zh else f"{season_zh}{light}"
    bits = [head, place, body]
    if mark_zh:
        bits.append(mark_zh)
    bits.append(camera)
    return "，".join(bit for bit in bits if bit)


def plan(profile: dict, count: int, style: str = "product", prompts: Iterable[str] = (),
         seed: str = "", offset: int = 0, axes: list[dict] | None = None) -> dict:
    """生成 count 条场景。

    axes：`batch_axes()` 已经排好的整批轴，本商品取自己那一段直接用（推荐路径）。
    不传就按 offset 现算（老调用方式，仍然保持"同一商品内地点不重复"）。
    """
    count = max(1, int(count))
    offset = max(0, int(offset or 0))
    prompts = [str(item).strip() for item in (prompts or []) if str(item or "").strip()]
    rng = _seed(seed or profile.get("title", ""), style, count, *prompts)
    is_model = str(style) == "model"
    maker = _scene_model if is_model else _scene_product
    if axes:
        # 整批轴已排好：直接按轴生成句子，prompt 只影响措辞不改轴
        scenes = []
        for index, row in enumerate(axes[:count]):
            prompt = prompts[index] if index < len(prompts) else None
            scenes.append(maker(rng, profile, index, prompt, axes=row))
        while len(scenes) < count:
            scenes.append(maker(rng, profile, len(scenes), None,
                               axes=axes[len(scenes) % len(axes)]))
        return {
            "scenes": scenes,
            "product": {
                "features": profile["features_en"],
                "wearer": profile.get("wearer") or "women",
                "is_intimate": bool(profile.get("is_intimate")),
                "for_children": bool(profile.get("for_children")),
                "season": (axes[0] or {}).get("season") if axes else "",
            },
            "source": "local",
            "unit_points": 0,
        }
    bank = LOCATIONS_MODEL if is_model else LOCATIONS_PRODUCT
    scenes: list[dict] = []
    used_locations: set[str] = set()
    # 序号只往前走：既保证全批轮转不撞，又保证同一商品内地点不重复。
    # （以前 dedupe 时把 index 改成 index % len(bank)，把轮转打乱了，反而更雷同）
    cursor = offset
    guard = 0
    while len(scenes) < count and guard < len(bank) * 4 + count * 4:
        guard += 1
        prompt = prompts[len(scenes)] if len(scenes) < len(prompts) else None
        scene = maker(rng, profile, cursor, prompt)
        cursor += 1
        if scene["axes"]["location"] in used_locations:
            continue
        used_locations.add(scene["axes"]["location"])
        scenes.append(scene)
    return {
        "scenes": scenes,
        "product": {
            "features": profile["features_en"],
            "wearer": profile.get("wearer") or "women",
            "is_intimate": bool(profile.get("is_intimate")),
            "for_children": bool(profile.get("for_children")),
        },
        "source": "local",
        "unit_points": 0,
    }


def _en_place(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text in PROMPT_PLACES:
        return PROMPT_PLACES[text]
    # 取最长的命中的地名，剩下没识别的部分保留在中文里（英文不硬塞）
    hits = [(key, value) for key, value in PROMPT_PLACES.items() if key in text]
    if hits:
        hits.sort(key=lambda row: len(row[0]), reverse=True)
        return hits[0][1]
    return "in a natural everyday setting"


EN_PREPOSITIONS = ("in ", "on ", "at ", "by ", "near ", "outside ", "inside ", "under ",
                   "over ", "beside ", "against ", "along ", "across ", "front ")


def _is_english(text: str) -> bool:
    """判断提示词是不是英文（字母为主、几乎没有汉字）。"""
    letters = sum(1 for char in text if char.isascii() and char.isalpha())
    chinese = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    return letters >= 3 and chinese == 0


def _prompt_anchor(raw: str) -> dict:
    """把用户提示词变成场景锚点：
    - 中文地名（卧室窗边）→ 用词表翻成英文状语；
    - 英文提示词（bedroom window / sunlit cafe patio）→ **原样**交给模型，不做语法改写；
    - 认不出的中文 → 原样保留。
    """
    text = str(raw or "").strip()
    if not text:
        return {"kind": "none", "zh": "", "en": ""}
    if _is_english(text):
        return {"kind": "en", "zh": text, "en": text}
    en = _en_place(text)
    if en and not en.startswith("in a natural everyday setting"):
        return {"kind": "zh_mapped", "zh": text, "en": en}
    return {"kind": "raw", "zh": text, "en": text}


def _scene_product(rng: random.Random, profile: dict, index: int, prompt: str | None,
                   axes: dict | None = None) -> dict:
    anchor = _prompt_anchor(prompt or "")
    if axes:
        # 整批轴已排好：地点/动作/机位/光线都按轴来，prompt 只作为"额外要求"加一句
        loc_zh, loc_en = axes["location_zh"], axes["location_en"]
        action_zh, action_en = axes["action_zh"], axes["action_en"]
        camera_zh, camera_en = axes["camera_zh"], axes["camera_en"]
        light_zh, light_en = axes["light_zh"], axes["light_en"]
        prop_zh, prop_en = PROPS[index % len(PROPS)]
        use_prop = rng.random() < 0.5
        clause_zh, clause_en = rng.choice(DETAIL_CLAUSES)
        body_zh = profile["short_zh"] if rng.random() < 0.75 else profile["features_zh"]
        body_en = "the " + (profile["short_en"] if rng.random() < 0.7 else profile["features_en"])
        mark = axes.get("mark")
        mark_en = str(mark[1]) if mark else ""
        en = (f"{loc_en[0].upper() + loc_en[1:]}, {body_en} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}."
              + (f" {mark_en[0].upper() + mark_en[1:]}." if mark_en else "")
              + f" A {camera_en} captures {clause_en}.")
        zh = (f"{(SEASON_ZH_PREFIX.get(axes.get('season'), ''))}{light_zh}，{loc_zh}，"
              f"{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": loc_en, "action": action_en, "camera": camera_en,
                     "light": light_en, "prop": prop_en, "shot": axes.get("shot"),
                     "season": axes.get("season")},
        }
    if anchor["kind"] == "none":
        loc_zh, loc_en = LOCATIONS_PRODUCT[index % len(LOCATIONS_PRODUCT)]
    else:
        loc_zh, loc_en = anchor["zh"], anchor["en"]
    action_zh, action_en = ACTIONS_PRODUCT[index % len(ACTIONS_PRODUCT)]
    camera_zh, camera_en = CAMERAS[(index * 5) % len(CAMERAS)]
    light_zh, light_en = LIGHTS[(index * 7) % len(LIGHTS)]
    prop_zh, prop_en = PROPS[index % len(PROPS)]
    use_prop = rng.random() < 0.55
    clause_zh, clause_en = rng.choice(DETAIL_CLAUSES)
    body_zh = profile["short_zh"] if rng.random() < 0.75 else profile["features_zh"]
    body_en = "the " + (profile["short_en"] if rng.random() < 0.7 else profile["features_en"])
    if anchor["kind"] == "en":
        # 英文提示词：原样当成「Setting — …」交给模型，绝不改写它的措辞
        zh = (f"场景：{anchor['zh']}。{light_zh}下，{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        en = (f"Setting — {anchor['en']}. The {profile['short_en']} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}. A {camera_en} captures {clause_en}.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": anchor["en"], "action": action_en, "camera": camera_en,
                     "light": light_en, "prop": prop_en, "prompt_mode": "verbatim"},
        }
    style = rng.randrange(3)
    if style == 0:
        zh = (f"{light_zh}下，{loc_zh}，{body_zh}{action_zh}"
              + (f"，旁边放着{prop_zh}" if use_prop else "")
              + f"，{camera_zh}拍出{clause_zh}。")
        en = (f"{loc_en[0].upper() + loc_en[1:]}, {body_en} {action_en}"
              + (f" beside {prop_en}" if use_prop else "")
              + f" under {light_en}. A {camera_en} captures {clause_en}.")
    elif style == 1:
        zh = (f"{loc_zh}，{light_zh}慢慢铺开，{body_zh}{action_zh}，"
              f"{camera_zh}记录下{clause_zh}。")
        en = (f"{loc_en[0].upper() + loc_en[1:]} in {light_en}, {body_en} {action_en}. "
              f"A {camera_en} records {clause_en}.")
    else:
        zh = (f"{light_zh}里，{loc_zh}，{body_zh}{action_zh}"
              + (f"，{prop_zh}就在旁边" if use_prop else "")
              + f"，{camera_zh}对准{clause_zh}。")
        en = (f"Under {light_en}, {body_en} {action_en} {loc_en}"
              + (f" with {prop_en} nearby" if use_prop else "")
              + f". A {camera_en} focuses on {clause_en}.")
    return {
        "zh": zh,
        "en": re.sub(r"\s+", " ", en).strip(),
        "axes": {"location": loc_en, "action": action_en, "camera": camera_en,
                 "light": light_en, "prop": prop_en},
    }


PERSONS_EXTRA = (
    ("高挑", "及腰长直发", "清冷", "tall", "long straight hair", "composed"),
    ("匀称", "齐耳短发", "利落", "slim", "chin-length bob", "neat"),
    ("微胖", "中长卷发", "温柔", "curvy", "mid-length curls", "gentle"),
    ("娇小", "高马尾", "活泼", "petite", "a high ponytail", "lively"),
    ("标准", "低丸子头", "知性", "average build", "a low bun", "bookish"),
    ("偏瘦", "微卷短发", "酷感", "lean", "short wavy hair", "edgy"),
    ("高挑", "半扎长发", "清爽", "tall", "half-tied long hair", "fresh"),
    ("匀称", "空气刘海", "甜美", "slim", "wispy bangs", "sweet"),
    # 2026-12-03 扩容：人物轴原来只有 14 种，80 篇里每人重复 6 次
    ("纤细", "黑色长直发", "安静", "slender", "long black hair", "quiet"),
    ("高挑", "侧分短发", "干练", "tall", "side-parted short hair", "crisp"),
    ("匀称", "低双马尾", "灵动", "average build", "low twin ponytails", "playful"),
    ("偏瘦", "蓬松短卷", "随性", "lean", "fluffy short curls", "casual"),
    ("娇小", "齐肩内扣", "温婉", "petite", "shoulder-length inward curl", "soft"),
    ("标准", "中分低马尾", "沉稳", "average build", "a middle-parted low ponytail", "calm"),
)

# 机位分三类：同款的几篇必须「有全身/环境、有近景细节」，不能全是一个距离
CAMERA_KIND = {
    "全身平视": "wide", "侧向中景": "wide", "长焦压缩背景": "wide", "低角度斜侧半身": "wide",
    "过肩视角": "wide", "斜 45° 半身": "wide",
    "微距质感特写": "close", "微俯近景": "close",
    "领口与门襟特写": "close", "袖口与下摆特写": "close", "面料纹理贴面特写": "close",
}

# ----------------------------------------------------------------- 季节轴（2026-12-03 新增）
# 以前 5 种光线全是「时刻」，没有任何季节信息：12 月拍冬装，prompt 里一个「冬」字都没有。
SEASONS_ZH = {"winter": "冬天", "spring": "春天", "summer": "夏天", "autumn": "秋天"}
# 句首用的季节前缀（场景句开头就点明季节，模型才会拍出当季感）
SEASON_ZH_PREFIX = {"winter": "冬日", "spring": "春日", "summer": "盛夏", "autumn": "深秋"}
SEASON_LIGHTS = {
    "winter": (
        ("冬日清晨的冷白散光", "cold pale winter morning light"),
        ("雪后阴天的柔和散射光", "soft diffused light after snow"),
        ("午后低角度暖光拉出长影", "low warm winter afternoon light with long shadows"),
        ("室内暖气暖黄灯映着窗外冷调", "warm indoor heating lamp against a cold window"),
        ("傍晚天色发蓝的冬日暮光", "blue-hour twilight on a winter evening"),
    ),
    "spring": (
        ("春日雨后湿润的柔光", "soft wet light after a spring shower"),
        ("樱花季斑驳的树影光", "dappled blossom-season light"),
        ("上午通透的清爽日光", "clear bright mid-morning spring light"),
        ("傍晚略带粉调的暖光", "warm pink-tinged spring dusk light"),
        ("阴天散开的漫射光", "flat diffused light under spring overcast"),
    ),
    "summer": (
        ("盛夏正午的强烈顶光", "harsh overhead midsummer light"),
        ("午后雷阵雨后的清凉逆光", "cool backlight after an afternoon thunderstorm"),
        ("空调房里偏冷的白炽光", "cool white light inside an air-conditioned room"),
        ("傍晚街灯刚亮的暖调光", "warm dusk light as streetlights come on"),
        ("树荫下被过滤的碎光", "fragmented light filtered through summer foliage"),
    ),
    "autumn": (
        ("深秋斜照的金色侧光", "golden side light of late autumn"),
        ("落叶时节的暖棕调光", "warm brown-toned light in leaf-fall season"),
        ("秋日清晨微凉的白光", "cool pale light of an autumn morning"),
        ("室内暖灯配窗外灰蓝天光", "warm indoor lamp against a grey-blue autumn sky"),
        ("多云的秋日下午漫射光", "diffused light on a cloudy autumn afternoon"),
    ),
}
# 季节的生活痕迹：不加这条，模型只会拍「干净棚拍感」，看不出季节
SEASON_MARKS = {
    "winter": (("空气里带冷感的哈气", "cold breath fog in the air"),
               ("裹着厚外套和围巾", "wrapped in a heavy coat and wool scarf"),
               ("室内暖气烘着的暖意", "the dry warmth of indoor heating"),
               ("光秃的行道树和灰白天空", "bare street trees under a pale grey sky")),
    "spring": (("风里有点湿润的凉意", "a damp chill in the breeze"),
               ("背景有刚开的花枝", "freshly blooming branches in the background"),
               ("外套轻薄、袖口挽起", "a light jacket with sleeves pushed up"),
               ("地面还留着雨后的水痕", "rain-wet pavement still glistening")),
    "summer": (("阳光把地面晒得发白", "sunlight bleaching the pavement"),
               ("手里拿着冰饮", "an iced drink in hand"),
               ("空气湿热、皮肤微汗", "hot humid air with a faint sheen of sweat"),
               ("树影浓密、蝉声很响", "dense leaf shade and loud cicadas")),
    "autumn": (("风里有凉意", "a cool snap in the breeze"),
               ("地上散着落叶", "fallen leaves scattered on the ground"),
               ("外套领子立起来挡风", "the collar turned up against the wind"),
               ("傍晚天色暗得早", "an early-darkening evening sky")),
}



def _scene_model(rng: random.Random, profile: dict, index: int, prompt: str | None,
                 axes: dict | None = None) -> dict:
    anchor = _prompt_anchor(prompt or "")
    if axes:
        # 整批轴已排好：地点/动作/机位/光线/人物都按轴来
        loc_zh, loc_en = axes["location_zh"], axes["location_en"]
        action_zh, action_en = axes["action_zh"], axes["action_en"]
        camera_zh, camera_en = axes["camera_zh"], axes["camera_en"]
        light_zh, light_en = axes["light_zh"], axes["light_en"]
        person = axes.get("person") or (tuple(PERSONS) + tuple(PERSONS_EXTRA))[index % 20]
        build_zh, hair_zh, mood_zh, build_en, hair_en, mood_en = person
        mark = axes.get("mark")
        mark_en = str(mark[1]) if mark else ""
        prefix = SEASON_ZH_PREFIX.get(str(axes.get("season") or ""), "")
        zh = (f"{prefix}{light_zh}，{loc_zh}，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
              f"{camera_zh}展示这件{profile['short_zh']}的上身效果。")
        build_phrase = build_en if build_en.endswith(("build", "fit")) else f"{build_en} build"
        en = (f"{loc_en[0].upper() + loc_en[1:]} under {light_en}, a Chinese woman with {build_phrase}, "
              f"{hair_en} and a {mood_en} vibe {action_en}."
              + (f" {mark_en[0].upper() + mark_en[1:]}." if mark_en else "")
              + f" A {camera_en} captures the {profile['short_en']} she is wearing.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": loc_en, "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                     "action": action_en, "camera": camera_en, "light": light_en,
                     "shot": axes.get("shot"), "season": axes.get("season")},
        }
    if anchor["kind"] == "none":
        loc_zh, loc_en = LOCATIONS_MODEL[index % len(LOCATIONS_MODEL)]
        mod_zh, mod_en = LOCATION_MODIFIERS[index % len(LOCATION_MODIFIERS)]
        loc_zh, loc_en = f"{loc_zh}，{mod_zh}", f"{loc_en} {mod_en}"
    else:
        loc_zh, loc_en = anchor["zh"], anchor["en"]
    action_zh, action_en = ACTIONS_MODEL[index % len(ACTIONS_MODEL)]
    camera_zh, camera_en = CAMERAS[(index * 5) % len(CAMERAS)]
    light_zh, light_en = LIGHTS[(index * 7) % len(LIGHTS)]
    persons = tuple(PERSONS) + PERSONS_EXTRA
    build_zh, hair_zh, mood_zh, build_en, hair_en, mood_en = persons[index % len(persons)]
    if anchor["kind"] == "en":
        zh = (f"场景：{anchor['zh']}。{light_zh}里，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
              f"{camera_zh}展示这件{profile['short_zh']}的上身效果。")
        en = (f"Setting — {anchor['en']}. In {light_en}, a Chinese woman with {build_en}, "
              f"{hair_en} and a {mood_en} vibe {action_en}. A {camera_en} captures the "
              f"{profile['short_en']} she is wearing.")
        return {
            "zh": zh,
            "en": re.sub(r"\s+", " ", en).strip(),
            "axes": {"location": anchor["en"], "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                     "action": action_en, "camera": camera_en, "light": light_en,
                     "prompt_mode": "verbatim"},
        }
    zh = (f"{light_zh}里，{loc_zh}，一位{hair_zh}、{mood_zh}风格的年轻女性{action_zh}，"
          f"{camera_zh}展示这件{profile['features_zh']}的上身效果。")
    en = (f"{loc_en[0].upper() + loc_en[1:]} in {light_en}, a Chinese woman with {build_en}, "
          f"{hair_en} and a {mood_en} vibe {action_en}. A {camera_en} captures the "
          f"{profile['features_en']} she is wearing.")
    return {
        "zh": zh,
        "en": re.sub(r"\s+", " ", en).strip(),
        "axes": {"location": loc_en, "person": f"{build_zh}、{hair_zh}、{mood_zh}",
                 "action": action_en, "camera": camera_en, "light": light_en},
    }
