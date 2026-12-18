"""从生图中心采集的商品主图中选择图生图参考。"""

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


def choose(paths):
    """以最靠前的完整商品图推断主推色，同色完整图内优先无遮挡横幅的款式图。"""
    sources = []
    for path in paths:
        path = Path(path)
        try:
            stat = path.stat()
        except OSError:
            continue
        sources.append((path, (stat.st_mtime_ns, stat.st_size)))
    candidates = [(path, candidate) for path, stamp in sources
                  if (candidate := _candidate(path, stamp))]
    if not candidates:
        # 白衣和浅灰背景接近，只在常规选图无结果时复查无横幅的完整商品图。
        candidates = [(path, candidate) for path, stamp in sources
                      if (candidate := _candidate(path, stamp, pale_background=True))]
    if not candidates:
        # 长款（半身裙/连衣裙/长裤）的模特图上下顶边，最后再放宽一次「上下贴边」。
        candidates = [(path, candidate) for path, stamp in sources
                      if (candidate := _candidate(path, stamp, allow_full_span=True))]
    if not candidates:
        return None
    anchor = candidates[0][1].color
    same_color = [(path, candidate) for path, candidate in candidates
                  if sum((a - b) ** 2 for a, b in zip(anchor, candidate.color)) <= 43 ** 2]
    return max(same_color, key=lambda entry: (
        not entry[1].banner, not entry[1].model, entry[1].center_detail))[0]
