"""从生图中心采集的商品主图中选择图生图参考。"""

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from statistics import median

from PIL import Image, ImageChops, ImageFilter, ImageOps


@dataclass(frozen=True)
class Candidate:
    color: tuple[float, float, float]
    banner: bool
    model: bool
    center_detail: float


def _main_component(mask):
    """忽略与商品分离的小字、水印和杂点。"""
    width, height = mask.size
    pending = {(i % width, i // width) for i, pixel in enumerate(mask.tobytes()) if pixel}
    largest = []
    while pending:
        region = [pending.pop()]
        for x, y in region:
            for point in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if point in pending:
                    pending.remove(point)
                    region.append(point)
        if len(region) > len(largest):
            largest = region
    return largest


@lru_cache(maxsize=1024)
def _candidate(path, stamp, *, pale_background=False, allow_full_span=False):
    """给一张主图打分；过不了「完整商品图」规则就返回 None。

    allow_full_span（2026-12-18 加）：半身裙 / 连衣裙 / 长裤这类长款，模特图里裙摆一直顶到
    画面上下边（`top<2`、`bottom>height-3`），原来会被「贴边=裁切了商品」整批拒掉
    （商品 975558897072 的 6 张全拒 → 8 篇「未找到能看清完整商品的参考图」）。
    这一档只放宽「上下贴边」，**左右仍要留边**（否则就是衣袖/领口特写，那类必须继续拒）。
    """
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((128, 128))
    except (OSError, ValueError):
        return None
    width, height = image.size
    if min(width, height) < 40:
        return None

    # 从上边缘取背景色，避免把棕色衣料当作肤色过滤。
    rim = [image.getpixel((x * (width - 1) // 8, y)) for x in range(9)
           for y in (1, height // 12)]
    base = tuple(int(median(channel)) for channel in zip(*rim))
    if pale_background and (min(base) < 210 or max(base) - min(base) > 18):
        return None
    difference = ImageChops.difference(image, Image.new("RGB", image.size, base))
    channels = difference.split()
    distance = ImageChops.lighter(channels[0], ImageChops.lighter(channels[1], channels[2]))
    threshold = 8 if pale_background else 24
    foreground = distance.point(lambda value: 255 if value >= threshold else 0).filter(ImageFilter.MedianFilter(3))
    # 横跨底边的促销条可用来判断这张图有贴字。保留条上方的衣色，用作默认颜色线索。
    wide_rows = [y for y in range(height * 3 // 4, height)
                 if sum(foreground.crop((0, y, width, y + 1)).tobytes()) > 255 * width * .86]
    banner = len(wide_rows) >= max(3, round(height * .035))
    end = wide_rows[0] if banner else height
    subject = _main_component(foreground.crop((0, 0, width, end)))
    if len(subject) < width * height * .13:
        return None
    xs, ys = zip(*subject)
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    if banner:
        # 角标可能通过促销条和主体连在一起。以衣身上半部分恢复横向范围。
        upper = [x for x, y in subject if y < top + (bottom - top) * .65]
        if upper:
            left, right = min(upper), max(upper)
    span_x, span_y = right - left, bottom - top
    if not span_x or not span_y:
        return None

    # 棚拍模特的头部通常窄于两肩。裤腿可以延伸到画面底部，衣袖仍需在两侧留边。
    head = [x for x, y in subject if top <= y < top + span_y * .13]
    model = bool(head) and max(head) - min(head) < span_x * .43
    model = model and span_y > height * .62 and span_y / span_x > 1.35
    if pale_background and (banner or model):
        return None
    # 肩袖、领口等近摄通常贴着画面边缘。排除这种裁切和狭长的品牌文字。
    full_length = allow_full_span and span_y >= height * .8 and span_x >= width * .25
    if (span_x < width * .28 or span_y < height * .34 or left < 2 or right > width - 3
            or (top < 2 and not full_length)
            or (not banner and not model and not full_length and bottom > height - 3)):
        return None

    torso_top, torso_bottom = (.23, .45) if model else (.32, .60)
    torso = [image.getpixel((x, y)) for x, y in subject
             if .31 < (x - left) / span_x < .69 and torso_top < (y - top) / span_y < torso_bottom]
    if not torso:
        return None
    color = tuple(median(channel) for channel in zip(*torso))
    # 同色、同样清楚时，中线有门襟、拉链或图案变化的完整图优先。
    center = image.convert("L").crop((left + int(span_x * .40), top + int(span_y * .23),
                                     left + int(span_x * .60), top + int(span_y * .78)))
    texture = ImageChops.difference(center, center.filter(ImageFilter.MedianFilter(3)))
    detail = sum(texture.tobytes())
    return Candidate(color, banner, model, detail / (center.width * center.height))


def _promo_rows(image, base, threshold=30, far=45):
    """底部有没有横跨整幅的促销条：整行颜色一致、又和背景色差得远。

    原来的判据是「这一行几乎全是前景」——遇到真实场景背景（街景/楼梯）时整幅都是前景，
    模特图会被误判成「有促销条」。这里改成看**行的颜色一致性 + 与背景的色差**。
    """
    width, height = image.size
    step = max(1, width // 32)
    rows = []
    for y in range(height * 3 // 4, height):
        row = [image.getpixel((x, y)) for x in range(0, width, step)]
        med = tuple(int(median(channel)) for channel in zip(*row))
        uniform = sum(1 for pixel in row
                      if sum((a - b) ** 2 for a, b in zip(pixel, med)) <= threshold ** 2)
        if uniform / len(row) >= .86 and sum((a - b) ** 2 for a, b in zip(med, base)) > far ** 2:
            rows.append(y)
    return rows


@lru_cache(maxsize=512)
def _portrait(path, stamp):
    """模特上身图能不能当 B（定人物）：允许半身/贴边，但必须有人穿、无促销条、颜色采得到。

    2026-12-19：商品 1090649688073 的 5 张主图里只有 1 张白底平铺通过了「完整商品图」规则，
    4 张模特图因为人物贴边/手臂伸出被判成裁切 —— 于是「有模特却不跟模特」。
    B 的职责是定人物（脸、发型、体型），不需要商品完整入镜，所以这里单独放宽。
    """
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((128, 128))
    except (OSError, ValueError):
        return None
    width, height = image.size
    if min(width, height) < 40:
        return None
    rim = [image.getpixel((x * (width - 1) // 8, y)) for x in range(9)
           for y in (1, height // 12)]
    base = tuple(int(median(channel)) for channel in zip(*rim))
    difference = ImageChops.difference(image, Image.new("RGB", image.size, base))
    channels = difference.split()
    distance = ImageChops.lighter(channels[0], ImageChops.lighter(channels[1], channels[2]))
    foreground = distance.point(lambda value: 255 if value >= 24 else 0).filter(ImageFilter.MedianFilter(3))
    if len(_promo_rows(image, base)) >= max(3, round(height * .035)):
        return None                      # 有促销条：上面带大字，人物特征不可信
    subject = _main_component(foreground)
    if len(subject) < width * height * .13:
        return None
    xs, ys = zip(*subject)
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    span_x, span_y = right - left, bottom - top
    if not span_x or not span_y or span_y < height * .45 or span_x < width * .25:
        return None
    # 脸：画面中上部要有肤色像素（模特图）——没有脸的全是平铺/细节图，不能定人物
    face = image.crop((int(width * .28), int(height * .03), int(width * .72), int(height * .38)))
    pixels = list(face.getdata())
    skin = sum(1 for r, g, b in pixels
               if r > 95 and g > 40 and b > 20 and r > g > b and r - g > 14 and r - b > 20)
    if skin / max(1, len(pixels)) < 0.05:
        return None
    torso = [image.getpixel((x, y)) for x, y in subject
             if .31 < (x - left) / span_x < .69 and .30 < (y - top) / span_y < .60]
    if not torso:
        return None
    color = tuple(median(channel) for channel in zip(*torso))
    center = image.convert("L").crop((left + int(span_x * .40), top + int(span_y * .23),
                                     left + int(span_x * .60), top + int(span_y * .78)))
    texture = ImageChops.difference(center, center.filter(ImageFilter.MedianFilter(3)))
    detail = sum(texture.tobytes())
    return Candidate(color, False, True, detail / max(1, center.width * center.height))


def choose(paths):
    """以最靠前的完整商品图推断主推色，同色完整图内优先无遮挡横幅的款式图。

    （旧入口）只要 A 的路径；A 的挑法和 choose_pair 完全一致。
    """
    pair = choose_pair(paths)
    return Path(pair["a"]["path"]) if pair["a"] else None


def _sources(paths):
    sources = []
    for index, path in enumerate(paths, 1):
        path = Path(path)
        try:
            stat = path.stat()
        except OSError:
            continue
        sources.append((path, index, (stat.st_mtime_ns, stat.st_size)))
    return sources


def _candidates(sources):
    for options in ({}, {"pale_background": True}, {"allow_full_span": True}):
        found = [(path, index, candidate) for path, index, stamp in sources
                 if (candidate := _candidate(path, stamp, **options))]
        if found:
            return found
    return []


def _digest(path):
    try:
        return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _describe(entry, role, reason):
    path, index, candidate = entry
    return {"role": role, "path": str(path), "index": index, "digest": _digest(path),
            "color": [int(round(value)) for value in candidate.color],
            "model": bool(candidate.model), "banner": bool(candidate.banner),
            "detail": round(float(candidate.center_detail), 3), "reason": reason}


def choose_pair(paths):
    """选 A（定商品）和 B（定人物），并带上原图位置、文件摘要、颜色依据和选中原因。

    A：最靠前的合格完整图定主推色 → 同色候选里挑正面完整、细节清楚、背景干净的那张；
       暂缺白底图时，干净清晰的同款模特图也可以当 A。
    B：同款同色的模特图（脸部清楚、无促销条），用来定人物；没有合格的就返回 None。
    """
    sources = _sources(paths)
    candidates = _candidates(sources)
    if not candidates:
        return {"a": None, "b": None, "candidates": 0, "anchor_color": [],
                "reason": "没有能看清完整商品的图"}
    anchor = candidates[0][2].color
    same = [entry for entry in candidates
            if sum((a - b) ** 2 for a, b in zip(anchor, entry[2].color)) <= 43 ** 2]
    picked = max(same, key=lambda entry: (
        not entry[2].banner, not entry[2].model, entry[2].center_detail))
    notes = ["正面完整、细节清楚"]
    if picked[2].model:
        notes.append("暂无白底图，用干净清晰的同款模特图")
    if picked[2].banner:
        notes.append("同色候选都有促销条，取最清楚的那张")
    a = _describe(picked, "A", "；".join(notes))
    # B 必须和 A 同色、是模特图、且没有促销条（有字就有「换模特」的风险）
    models = [entry for entry in same
              if entry[2].model and not entry[2].banner and entry[0] != picked[0]]
    portrait_reason = "同款同色模特图，脸部清楚、无促销条"
    if not models:
        # 模特上身图常因人物贴边/手臂伸出被「完整商品图」规则拒掉：单独按人像再看一遍
        portraits = []
        for path, index, stamp in sources:
            if path == picked[0]:
                continue
            candidate = _portrait(path, stamp)
            if candidate is None:
                continue
            if sum((a - b) ** 2 for a, b in zip(anchor, candidate.color)) <= 43 ** 2:
                portraits.append((path, index, candidate))
        if portraits:
            models = portraits
            portrait_reason = "同款同色模特上身图（原图被完整商品规则拒了，按人像单独取证：有脸、无促销条）"
    b = None
    if models:
        best = max(models, key=lambda entry: (entry[2].center_detail, -entry[1]))
        b = _describe(best, "B", portrait_reason)
    alternates = [_describe(entry, "alt", "同色备选，串色或图片来源失效时切换")
                  for entry in same if entry[0] not in (picked[0], (best[0] if b else None))]
    return {"a": a, "b": b, "alternates": alternates[:4], "candidates": len(candidates),
            "anchor_color": [int(round(value)) for value in anchor], "reason": ""}
