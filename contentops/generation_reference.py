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
    crop_top: float = 0.0          # 模特图**保留比例**（上方 X%，去掉底部促销条；0 = 没裁）
    people: int = 1               # 画面里几个模特（搭配图/合影 > 1，不能当正片参考）


def _skin_parts(image):
    """肤色连通域 [(面积, 质心x, 质心y)]，按 2 像素步长采样。"""
    width, height = image.size
    points = set()
    for y in range(0, height, 2):
        for x in range(0, width, 2):
            r, g, b = image.getpixel((x, y))
            # 肤色：比之前的「r>95 且 r>g>b」严一点——深棕/驼色衣服原来也会被当肤色，
            # 脸和下装连成一片之后就没法数脸了（2026-12-19）
            if (r > 130 and g > 80 and b > 50 and r > g > b
                    and 15 < r - g < 80 and 25 < r - b < 130):
                points.add((x, y))
    parts = []
    pending = set(points)
    while pending:
        stack = [pending.pop()]
        size = 0
        sx = sy = 0
        while stack:
            x, y = stack.pop()
            size += 1
            sx += x
            sy += y
            for neighbour in ((x - 2, y), (x + 2, y), (x, y - 2), (x, y + 2),
                              (x - 2, y - 2), (x + 2, y + 2), (x - 2, y + 2), (x + 2, y - 2)):
                if neighbour in pending:
                    pending.remove(neighbour)
                    stack.append(neighbour)
        parts.append((size, sx / size, sy / size))
    return parts


def _face_count(image):
    """画面里几个人：上半部的「脸大小」肤色块**按横向位置聚类**（脸+脖子+手算同一个人）。

    2026-12-19：960249452950 的 A 选中三人合影搭配图 → 出图画出三个人，所以要数人；
    但把每个肤色块都当一张脸会把「脸+脖子+两只手」数成 5 个人 → 1101766594000 的
    模特图被误判成 5 人，B 选不出来，退回生成的中模。所以按 x 聚类，相隔 >12% 画幅才算另一个人。
    注意：这只是**启发式估计**（米色/棕色背景也会被算成肤色，实测还会多算），所以调用方只把它
    当「优先单人」的偏好，不要当硬门槛。
    """
    width, height = image.size
    total = width * height
    faces = []
    for size, cx, cy in _skin_parts(image):
        share = size / total
        if 0.0008 <= share <= 0.12 and cy < height * 0.35:
            faces.append((cx, size))
    clusters = []
    for cx, _size in sorted(faces):
        if clusters and cx - clusters[-1][-1] < width * 0.12:
            clusters[-1].append(cx)
        else:
            clusters.append([cx])
    return len(clusters)


def _people_count(image):
    """画面里几个人（按脸数；认不出脸时按 1 处理，交给别的规则判断）。"""
    return max(1, _face_count(image))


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
    # 新促销版式（浅底 + 红价签）不能作为 A：A 定商品，会把促销文字一起带进图。
    if _has_price_tag(image):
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
    return Candidate(color, banner, model, detail / (center.width * center.height),
                     0.0, _people_count(image))


def _promo_rows(image, base, close=45, far=45):
    """底部有没有横跨整幅的促销条/大字条：整行颜色一致、和背景色差远、且是「牌子那样」的色。

    2026-12-19：原来要求 ≥86% 像素落在中位色 ±30 以内，带文字的促销条（红底白字/白底黑字）
    根本达不到 → 1085102977848 的 B 榜着「双12狂欢节 279.9」「BASIC HOUSE」大字被当成干净模特图，
    结果生成图把促销条一起画出来了。这里改成：颜色一致性 55% + 与背景色差 + 色饱和度/亮度特征。
    """
    width, height = image.size
    step = max(1, width // 40)
    rows = []
    for y in range(height * 3 // 5, height):
        row = [image.getpixel((x, y)) for x in range(0, width, step)]
        med = tuple(int(median(channel)) for channel in zip(*row))
        alike = sum(1 for pixel in row
                    if sum((a - b) ** 2 for a, b in zip(pixel, med)) <= close ** 2)
        far_bg = sum((a - b) ** 2 for a, b in zip(med, base)) > far ** 2
        spread = max(med) - min(med)
        bright = sum(med) / 3
        if alike / len(row) >= .55 and far_bg and (spread > 35 or bright > 200 or bright < 60):
            rows.append(y)
    return rows


def _has_price_tag(image):
    """识别 2026-12-26 起的新促销版式：浅色横条 + 左下/底部高饱和红色价签块。

    原来的条幅检测只认「整行同色、颜色与背景差很远」的深色横条；这批图底部是
    白/浅灰横条，价格块只占左下角，整行颜色不一致，所以被误判成干净参考图。
    这里改用连通域：底部出现一块宽而矮、填充率高的红色矩形（价签）就判定有促销贴图。
    """
    try:
        import cv2
        import numpy as np

        if image.mode != "RGB":
            image = image.convert("RGB")
        width, height = image.size
        if not width or not height:
            return False
        thumb = image.resize((180, max(1, int(height * 180 / width))))
        arr = np.asarray(thumb).astype(np.int16)
        red, green, blue = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        mask = ((red > 125) & (red - green > 45) & (red - blue > 45)
                & (green < 115) & (blue < 115)).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
        height, width = mask.shape
        for index in range(1, count):
            x, y, w, h, area = stats[index]
            # 价签块必须真正贴到底边（≥92% 高度）；老版「整条深红横幅 + 左上角红块」
            # 的红块底部只在 88% 左右，不能误判成新价签（它有 _promo_rows 单独处理）。
            if (y + h >= height * 0.92 and y >= height * 0.45
                    and width * 0.12 <= w <= width * 0.60
                    and height * 0.045 <= h <= height * 0.35
                    and area / max(1, w * h) > 0.35):
                return True
    except Exception:  # noqa: BLE001 - 图片坏/缺少 cv2 时退回旧检测，不影响出图
        return False
    return False


@lru_cache(maxsize=512)
def _portrait(path, stamp):
    """模特上身图能不能当 B（定人物）：允许半身/贴边，但必须有人穿、无大字、颜色采得到。

    2026-12-19：商品 1090649688073 的 5 张主图里只有 1 张白底平铺通过了「完整商品图」规则，
    4 张模特图因为人物贴边/手臂伸出被判成裁切 —— 于是「有模特却不跟模特」。
    B 的职责是定人物（脸、发型、体型），不需要商品完整入镜，所以这里单独放宽。

    底部带促销条（双12狂欢节 279.9……）的模特图：**先裁掉促销条再用**（脸和上半身都在上面），
    否则即梦会照着参考图把促销条一起画出来（1085102977848 实测）。
    crop_top 记录**保留比例**（= 促销条上沿 / 画面高，约 0.85；0 = 没裁）。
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
    # 2026-12-29：浅底红价签的新促销图，无法安全裁掉「BASIC HOUSE」大字；
    # 整张拒掉，宁可这篇不用模特参考（走生成人设），也不能把促销条带进成图。
    if _has_price_tag(image):
        return None
    rim = [image.getpixel((x * (width - 1) // 8, y)) for x in range(9)
           for y in (1, height // 12)]
    base = tuple(int(median(channel)) for channel in zip(*rim))
    crop_top = 0.0
    promo = _promo_rows(image, base)
    # 2026-12-25：1094334378879 的模特参考图是「BASIC HOUSE 大字 + 双旦礼遇季红条」的促销图，
    # _promo_rows 只认出 2 行（门槛 4 行）→ B 被当成「无促销条」用了 → 生成图整套照搬横幅。
    # 再拿 _candidate 里那套「底部横跨整幅的高对比行」兜一次底（那张图这里认出 20 行）。
    if len(promo) < max(3, round(height * .035)):
        difference = ImageChops.difference(image, Image.new("RGB", image.size, base))
        channels = difference.split()
        distance = ImageChops.lighter(channels[0], ImageChops.lighter(channels[1], channels[2]))
        band = distance.point(lambda value: 255 if value >= 24 else 0).filter(ImageFilter.MedianFilter(3))
        wide = [y for y in range(height * 3 // 4, height)
                if sum(band.crop((0, y, width, y + 1)).tobytes()) > 255 * width * .86]
        if len(wide) >= max(3, round(height * .035)):
            # 往上把同一块大字/条幅的行也收进来：_candidate 只从 3/4 高度开始扫，这张图的
            # 大字从 94/128 就开始了（96 才算「宽行」）→ 不往上收，裁完底部还留半截字。
            top = min(wide)
            while top > height * .45:
                cover = sum(band.crop((0, top - 1, width, top)).tobytes()) > 255 * width * .5
                if not cover:
                    break
                top -= 1
            promo = list(range(top, max(wide) + 1))
    if len(promo) >= max(3, round(height * .035)):
        top = min(promo) - 2
        if top < height * .45:
            return None                  # 促销条太高，裁掉就没人物了
        crop_top = top / height
        image = image.crop((0, 0, width, top))
        width, height = image.size
        rim = [image.getpixel((x * (width - 1) // 8, y)) for x in range(9)
               for y in (1, height // 12)]
        base = tuple(int(median(channel)) for channel in zip(*rim))
    difference = ImageChops.difference(image, Image.new("RGB", image.size, base))
    channels = difference.split()
    distance = ImageChops.lighter(channels[0], ImageChops.lighter(channels[1], channels[2]))
    foreground = distance.point(lambda value: 255 if value >= 24 else 0).filter(ImageFilter.MedianFilter(3))
    # 注：不再用「中部大片白色像素」判品牌大字——白色内搭/白衣裳会被误伤（1085102977848 的 #2 就是）。
    # 品牌大字的残留风险交给提示词里的「不要出现任何文字/logo」兜底。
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
    pixels = list(face.get_flattened_data()) if hasattr(face, "get_flattened_data") else list(face.getdata())
    skin = sum(1 for r, g, b in pixels if r > 115 and g > 60 and b > 40 and r > g > b
               and 12 < r - g < 90 and 22 < r - b < 140)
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
    return Candidate(color, False, True, detail / max(1, center.width * center.height), crop_top,
                     _people_count(image))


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
            "detail": round(float(candidate.center_detail), 3), "people": int(candidate.people),
            "reason": reason}


def _cropped_portrait(path, crop_top):
    """把底部促销条裁掉存成可上传的参考图；返回新路径（裁不出来就返回 None）。

    2026-12-19 修：crop_top 是**保留比例**（`_portrait` 里 = 促销条上沿 / 画面高，约 0.85），
    这里原来算成 `height * (1 - crop_top)`（只留上方 15% = 一条头发丝的横条），传去即梦的
    参考图就只剩头顶 → 1101705636250 整批 8 篇出的图完全不对（浅蓝棒球领棉服画成棕色面包羽绒服）。
    """
    if crop_top <= 0:
        return None
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            width, height = image.size
            box = (0, 0, width, max(1, int(height * crop_top)))
            cropped = image.crop(box)
            folder = Path(__file__).resolve().parents[1] / "data" / "tmp" / "refcrop"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"b-{hashlib.sha256(str(path).encode()).hexdigest()[:12]}-{int(crop_top * 100)}.jpg"
            cropped.save(target, "JPEG", quality=95)
            return target
    except (OSError, ValueError):
        return None


# 2026-12-22：同一档候选（都是无促销条、单人、白底平铺）里，**靠前的就是正面**。
# 商品 1101759629364（毛呢阔腿裤）第 5 张是白底正面、第 6 张是白底背面，两张 detail 只差 11%
# （3.093 / 3.443，背面那条多了个贴袋和松紧腰头）—— 原来按 detail 取大，选中了背面，
# 出图就把后袋画到了正面（运营：「参考图选错了，选成裤子的背面了」）。
# 淘宝主图的顺序约定是「正面先、背面后」，所以档内改成：**主图顺序优先**，
# 只有排在后面的图细节明显更多（≥ DETAIL_MARGIN 倍中心纹理）才越过它。
DETAIL_MARGIN = 1.5


def _pick_front(group):
    """同档候选里挑一张：靠前优先，除非后面的中心纹理明显更多（≥ DETAIL_MARGIN 倍）。

    group 必须已按主图顺序排好（_candidates 的输出就是）。
    """
    if not group:
        return None
    best_detail = max(entry[2].center_detail for entry in group)
    floor = best_detail / DETAIL_MARGIN
    for entry in group:
        if entry[2].center_detail >= floor:
            return entry
    return group[0]


def _tier(entry):
    """A 的档次（越高越好）：无促销条 > 单人 > 不是模特图（白底平铺 > 模特上身）。"""
    return (not entry[2].banner, entry[2].people <= 2, not entry[2].model)


def choose_pair(paths):
    """选 A（定商品）和 B（定人物），并带上原图位置、文件摘要、颜色依据和选中原因。

    A：最靠前的合格完整图定主推色 → 同色候选里挑正面完整、细节清楚、背景干净的那张；
       暂缺白底图时，干净清晰的同款模特图也可以当 A。
       （2026-12-22）同档里改成主图顺序优先，见 DETAIL_MARGIN / _pick_front。
    B：同款同色的模特图（脸部清楚、无促销条），用来定人物；没有合格的就返回 None。
    """
    sources = _sources(paths)
    candidates = _candidates(sources)
    if not candidates:
        # 2026-12-19：1101705636250 的 5 张主图全是「街拍模特 + 促销条」，没有一张白底/完整商品图
        # → 原来直接返回「没找到能看清完整商品的参考图」，整批报错。退一步：裁掉底部条幅的实拍模特图
        # 也能当 A（商品细节靠提示词里的商品锁定），B 复用同一张（人物也来自它）。
        portraits = []
        for path, index, stamp in sources:
            candidate = _portrait(path, stamp)
            if candidate is None or candidate.people > 3:
                continue
            # 退一步当 A 的条件更严：画面里必须真的有一张脸（布料特写不算人）
            with Image.open(path) as source:
                thumb = ImageOps.exif_transpose(source).convert("RGB")
                thumb.thumbnail((128, 128))
            if _face_count(thumb) < 1:
                continue
            portraits.append((path, index, candidate))
        if not portraits:
            return {"a": None, "b": None, "candidates": 0, "anchor_color": [],
                    "reason": "没有能看清完整商品的图"}
        best = _pick_front([entry for entry in portraits if entry[2].people <= 2] or portraits)
        notes = "没有白底完整图，用实拍模特图当 A"
        crop_top = getattr(best[2], "crop_top", 0.0) or 0.0
        if crop_top:
            cropped = _cropped_portrait(best[0], crop_top)
            if cropped is not None:
                best = (cropped, best[1], best[2])
                notes += f"（底部促销条已裁掉、保留上方 {round(crop_top * 100)}%）"
        a_entry = _describe(best, "A", notes)
        b_entry = dict(a_entry, role="B", reason="A 本身是实拍模特图，人物也取自同一张")
        return {"a": a_entry, "b": b_entry, "alternates": [], "candidates": len(portraits),
                "anchor_color": [int(round(value)) for value in best[2].color], "reason": ""}
    anchor = candidates[0][2].color
    same = [entry for entry in candidates
            if sum((a - b) ** 2 for a, b in zip(anchor, entry[2].color)) <= 43 ** 2]
    # A 优先：无促销条 > **单人图**（多人搭配图会把几个人一起画出来）> 不是模特图（白底平铺）；
    # 同档里按主图顺序取正面（靠前优先，后面的图细节要明显更多才越过它，见 _pick_front）。
    best_tier = max(_tier(entry) for entry in same)
    picked = _pick_front([entry for entry in same if _tier(entry) == best_tier])
    notes = ["正面完整、细节清楚"]
    if picked[2].model:
        notes.append("暂无白底图，用干净清晰的同款模特图")
    if picked[2].people > 2:
        notes.append(f"同色候选都是多人搭配图（{picked[2].people} 人），取细节最清楚的那张")
    if picked[2].banner:
        notes.append("同色候选都有促销条，取最清楚的那张")
    a = _describe(picked, "A", "；".join(notes))
    # B 必须和 A 同色、是模特图、且没有促销条（有字就有「换模特」的风险）。
    # 人数只作**偏好**不作硬门槛：人数是肤色块启发的估计，背景是米色/棕色建筑时会把背景算成人
    # （1101766594000 的单人羽绒服街拍被判成 3 人 → B 被拒 → 退回生成的中模）。
    models = [entry for entry in same
              if entry[2].model and not entry[2].banner
              and entry[0] != picked[0]]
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
    if picked[2].banner:
        # 2026-12-26 运营：「1086401730406 还有这种水印问题，怎么老是周而复始的出现？」
        # 这个商品同色候选全带促销条 → A 是带「BASIC HOUSE」大字 + 价格条的图，即梦照抄进了成图。
        # A 带促销条就干脆不用它：拿同色、无促销条的模特上身图当 A（同时当 B）。
        # 宁可少一张完整平铺图（靠提示词锁商品），也别把水印带进成图。没有干净的才保持原样。
        clean = [entry for entry in models if not entry[2].banner]
        if clean:
            best_clean = _pick_front(sorted(
                [entry for entry in clean if entry[2].people <= 2] or clean,
                key=lambda entry: entry[1]))
            a = _describe(best_clean, "A", "同色候选都带促销条 → 改用同色、无促销条的模特上身图当 A")
            b = _describe(best_clean, "B", "A 本身是干净的同色模特上身图，人物也取自同一张")
            crop_top = getattr(best_clean[2], "crop_top", 0.0) or 0.0
            if crop_top:
                cropped = _cropped_portrait(best_clean[0], crop_top)
                if cropped is not None:
                    for entry in (a, b):
                        entry["source_path"] = str(best_clean[0])
                        entry["path"] = str(cropped)
                        entry["crop_top"] = round(float(crop_top), 3)
            return {"a": a, "b": b, "alternates": [], "candidates": len(candidates),
                    "anchor_color": [int(round(value)) for value in best_clean[2].color],
                    "reason": ""}
    b = None
    note = portrait_reason
    if models:
        # 模特图同样按主图顺序取正面（靠前优先，细节要明显更多才越过它）
        single = [entry for entry in models if entry[2].people <= 2]
        best = _pick_front(sorted(single or models, key=lambda entry: entry[1]))
    else:
        # 2026-12-19：同色模特图一张都没有时（960249452950 牛仔裤只有一张棚拍模特图、
        # 1016490822306 只有带促销条的模特图），B 空着 → 人物退回「生成一个中国模特」。
        # A 本身就是带脸的实拍模特图时，把同一张当 B（人物沿用原模特），
        # 比退回生成中模更接近真实商品图。
        stamps = {path: stamp for path, _index, stamp in sources}
        portrait = _portrait(picked[0], stamps.get(picked[0], ("", "")))
        best = (picked[0], picked[1], portrait) if portrait is not None else None
        note = "A 本身是带脸的实拍模特图（没有第二张同色模特图），人物沿用同一张"
    if best is not None:
        b = _describe(best, "B", note)
        if best[2].people > 2:
            b["reason"] = f"{note}；估计画面里有 {best[2].people} 个人，是唯一同色模特图"
        crop_top = getattr(best[2], "crop_top", 0.0) or 0.0
        if crop_top:
            # 底部促销条裁掉再用：原图照旧记着（溯源），真正上传的是裁过的文件
            cropped = _cropped_portrait(best[0], crop_top)
            if cropped is not None:
                b["source_path"] = str(best[0])
                b["path"] = str(cropped)
                b["crop_top"] = round(float(crop_top), 3)
                b["reason"] = (f"{note}；原图底部有条幅（促销/时间），"
                               f"已裁掉、保留上方 {round(float(crop_top) * 100)}% 再用")
    alternates = [_describe(entry, "alt", "同色备选，串色或图片来源失效时切换")
                  for entry in same
                  if entry[0] not in (picked[0], (best[0] if best is not None else None))]
    return {"a": a, "b": b, "alternates": alternates[:4], "candidates": len(candidates),
            "anchor_color": [int(round(value)) for value in anchor], "reason": ""}


# 2026-12-30：1104847693600（蓝色小羊毛衣）4 张背身图又把正面的小羊印到了后背。
# 提示词已经写了「背面素面、正面图案不得出现在后背」，模型仍不遵守。
# ORB 局部特征匹配：把成品与参考图 A 做同源几何匹配，若背身图能匹配出很多
# 参考图上的正面图案（RANSAC 内点高），就是模型把正面图案复制到了后背。
# 当前批次实测：正常背身图 2–39 个内点；把正面小羊印到后背的 4 张是 56–114 个。
# 2026-12-31 运营指定阈值 25：宁可多拦（重出一次），也不要放过正面图案上后背。
MOTIF_BACK_INLIERS = 25


def motif_inliers(path, reference):
    """成品与参考图 A 的同源特征内点数。只用于背身场景做「正面图案被复制到后背」的强校验。"""
    try:
        import cv2
        import numpy as np
        from PIL import Image, ImageOps

        def load(value):
            try:
                target = Path(str(value))
                if not target.is_file():
                    return None
                with Image.open(target) as source:
                    return cv2.cvtColor(
                        np.asarray(ImageOps.exif_transpose(source).convert("RGB")),
                        cv2.COLOR_RGB2GRAY)
            except (OSError, ValueError):
                return None

        image, other = load(path), load(reference)
        if image is None or other is None:
            return 0
        orb = cv2.ORB_create(nfeatures=1000)
        first, descriptors_a = orb.detectAndCompute(other, None)
        second, descriptors_b = orb.detectAndCompute(image, None)
        if descriptors_a is None or descriptors_b is None or len(second) < 4:
            return 0
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        good = [match for match in matcher.match(descriptors_a, descriptors_b)
                if match.distance < 50]
        if len(good) < 4:
            return 0
        source = np.float32([first[match.queryIdx].pt for match in good]).reshape(-1, 1, 2)
        target = np.float32([second[match.trainIdx].pt for match in good]).reshape(-1, 1, 2)
        _homography, mask = cv2.findHomography(source, target, cv2.RANSAC, 5.0)
        return int(mask.sum()) if mask is not None else 0
    except Exception:  # noqa: BLE001 - 缺 cv2/坏图时不拦出图
        return 0
