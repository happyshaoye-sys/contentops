"""本地文案生成器：替代素材大师的 `/api/search-material/copy`。

素材大师的文案口径（实测 3 条变体反推）：
  title  15~17 字：情绪钩子 + 品类，常见「秋冬自带松弛感！复古翻领毛衣开衫」
  body   4 句 ~20 字/句，依次是：①材质质感 ②领型/门襟细节 ③版型与显瘦 ④搭配场景收束
  topics 4 个 # 标签：风格 / 单品 / 场景 / 季节

本实现：词库 + 句式模板 + 组合去重，句数与标签数与它一致；标题硬限 30 字（平台上限）。
对外入口：write(profile, scenes, count) -> [{"title","body","topics"}]
"""

from __future__ import annotations

import random
from typing import Iterable

HOOKS = (
    "秋冬自带松弛感", "一眼心动的软糯感", "穿上就不想脱", "温柔感直接拉满",
    "这件上身太显气质", "随手一穿就很高级", "氛围感被它拿捏了", "显瘦到这个程度",
    "秋日衣橱必备", "软乎乎的质感谁懂",
)
HOOKS_BY_SEASON = {
    "秋冬": ("秋冬自带松弛感", "秋日衣橱必备", "入冬第一件就该是它"),
    "春夏": ("春夏清爽感", "一穿就有度假感", "薄薄一件刚刚好"),
}

MATERIAL_LINES = (
    "软糯细腻的{material}质感，上手轻柔不扎，",
    "摸起来蓬松细腻，{material}的肌理感一眼心动，",
    "质感在线的{material}，贴身也不闷不痒，",
    "细看是很有层次的花纱纹理，{material}透气又保暖，",
)
DETAIL_LINES = (
    "{collar}把颈线修饰得很干净，{detail}利落不拖沓。",
    "{collar}搭配{detail}，基础款里少见的精致感。",
    "很喜欢的{collar}设计，配{detail}整件都不显单调。",
    "小{collar}加上{detail}，细节比路人款高级一档。",
)
# 标题/画像里没抓到他领型时的兜底句（别硬塞「小常规」这类怪词）
DETAIL_LINES_NO_COLLAR = (
    "细节用{detail}收得很干净，基础款里少见的精致感。",
    "领口和{detail}都做得很利落，整件不显单调。",
    "很耐看的{detail}设计，凑近看才知道质感好在哪。",
    "走线和{detail}都处理得干净，细节比路人款高级一档。",
)
FIT_LINES = (
    "{fit}包容度很好，微胖也能穿，{effect}。",
    "{fit}上身不臃肿，{effect}，坐着也不勒。",
    "肩线做得很稳，{fit}自然垂坠，{effect}。",
    "{fit}藏肉又显高，{effect}，怎么穿都舒服。",
)
EFFECTS = ("显瘦一圈", "比例看着更挺", "遮住小肚腩", "腰线自然就出来了", "视觉上瘦了半码")
SCENE_LINES = (
    "配{lower}就是{style}那味，通勤约会都撑得住。",
    "搭{lower}再踩双短靴，{style}氛围感直接拉满。",
    "日常出门配{lower}，{style}还带点慵懒。",
    "换成{lower}也能穿，{style}一套就出门。",
)
LOWERS = ("深色半身裙", "阔腿牛仔裤", "直筒西裤", "百褶裙", "黑色打底裤", "亚麻长裤")
SEASON_TAGS = ("#秋冬穿搭", "#秋日穿搭", "#入冬搭配", "#换季穿搭")

TITLE_PATTERNS = (
    "{hook}！{style}{category}",
    "{hook} {style}{category}太戳了",
    "{hook}！这件{category}真的绝",
    "{style}{category}｜{hook}",
)
# 画像里没有品类时（标题抓不到），用不带品类的句式，避免出现「简约单品」这种怪词
TITLE_PATTERNS_NO_CAT = (
    "{hook}！这件真的太好穿了",
    "{hook}，上身比想的还好看",
    "{hook}！秋冬就锁死这一件",
    "{hook} 一眼就心动的那种",
)


def _pick(rng: random.Random, table: Iterable[str]) -> str:
    table = list(table)
    return table[rng.randrange(len(table))]


def _season_of(profile: dict) -> str:
    text = str(profile.get("title") or "")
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
    tags.append(_pick(random.Random(len(tags) + len(str(scene))), SEASON_TAGS))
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
    """生成 count 条 {title, body, topics} 文案变体（逐条换词，避免撞句）。"""
    count = max(1, int(count))
    scenes = list(scenes or [])
    rng = random.Random(f"{seed}|{profile.get('title', '')}|{count}")
    hooks = list(HOOKS_BY_SEASON[_season_of(profile)]) + list(HOOKS)
    style = profile.get("style_zh") or "简约"
    category = profile.get("category_zh") or "单品"
    material = profile.get("material_zh") or "针织"
    collar = profile.get("collar_zh") or "常规"
    detail = profile.get("detail_zh") or "门襟细节"
    fit = profile.get("fit_zh") or "宽松版型"
    variants = []
    has_category = category not in ("", "单品")
    has_collar = bool(collar) and collar not in ("常规", "长袖")
    patterns = TITLE_PATTERNS if has_category else TITLE_PATTERNS_NO_CAT
    detail_bank = DETAIL_LINES if has_collar else DETAIL_LINES_NO_COLLAR
    for index in range(count):
        hook = hooks[index % len(hooks)] if index < len(hooks) else rng.choice(hooks)
        title = _pick(rng, patterns).format(hook=hook, style=style, category=category)
        lines = [
            _pick(rng, MATERIAL_LINES).format(material=material),
            _pick(rng, detail_bank).format(collar=collar, detail=detail),
            _pick(rng, FIT_LINES).format(fit=fit, effect=_pick(rng, EFFECTS)),
            _pick(rng, SCENE_LINES).format(lower=_pick(rng, LOWERS), style=style),
        ]
        scene = scenes[index] if index < len(scenes) else (scenes[-1] if scenes else None)
        variants.append({
            "title": title[:30],
            "body": "\n".join(lines)[:1000],
            "topics": _tags(profile, scene, index),
        })
    return variants
