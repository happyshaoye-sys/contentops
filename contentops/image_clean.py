"""挑「干净」的主图：淘宝主图经常带促销贴图（BASIC HOUSE 大字、超级立减横幅、价格 179.9…）。

即梦是**图生图**，参考图上有什么它就会画回来——贴图进了生成结果，等于整篇作废。
不用 OCR，就用两条很便宜的图像统计量（全是 Pillow 的 C 实现，几百毫秒）：

1. `bottom_edge`：图片底部 16% 的边缘密度。促销横幅（色块 + 大字 + 价格）边缘极密，
   干净的服装图底部通常是纯背景，边缘很少。
2. `mid_white`：画面中部 45%–75% 的纯白占比。「BASIC HOUSE」这类白色大字会把它顶上去；
   白底商品图的白色在**四周**而不是正中间，所以窗口错开。

打分越小越干净；同一个商品的多张主图**互相比较**比单看阈值靠谱得多
（活动期第一张 100% 带贴图，第 2–4 张通常就是干净的棚拍图）。
"""

from __future__ import annotations

from pathlib import Path

CLEAN_HINT = 0.6      # 绝对阈值：分数低于它基本可以认定没有贴图（只在只有一张图时才用）

# resolve_main_image 会被 tick 的自愈循环反复调用，评分结果按「路径+大小+修改时间」缓存，
# 免得每几秒就把同一批图重新算一遍。
_CACHE = {}


def noise_score(path):
    """越小越干净；读不了图就返回一个中性偏大的值。"""
    try:
        stat = Path(str(path)).stat()
    except OSError:
        return 1.0
    stamp = (int(stat.st_mtime), stat.st_size)
    cached = _CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    score = _noise_score_uncached(path)
    _CACHE[str(path)] = (stamp, score)
    return score


def _noise_score_uncached(path):
    try:
        from PIL import Image, ImageFilter, ImageStat
    except Exception:  # noqa: BLE001
        return 1.0
    try:
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            if width < 40 or height < 40:
                return 1.0
            gray = rgb.convert("L")
            # 底部横幅区（促销条通常压在这里）
            bottom = gray.crop((0, int(height * 0.84), width, height))
            bottom_edges = ImageStat.Stat(bottom.filter(ImageFilter.FIND_EDGES)).mean[0]
            # 中部白色大字区
            mid = gray.crop((0, int(height * 0.45), width, int(height * 0.75)))
            histogram = mid.histogram()
            total = max(1, sum(histogram))
            mid_white = sum(histogram[240:]) / total
            scale, offset = bottom_edges / 40.0, mid_white / 0.06
    except Exception:  # noqa: BLE001
        return 1.0
    return round(scale * 0.65 + offset * 0.35, 4)


def pick_cleanest(paths):
    """多张候选里挑分数最低的；只有一张就直接返回（不看分数，避免误杀）。"""
    candidates = [Path(str(path)) for path in (paths or [])]
    candidates = [path for path in candidates if path.is_file()]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    scored = sorted(((noise_score(path), index, path) for index, path in enumerate(candidates)))
    return scored[0][2]


def describe(paths):
    """给工具/日志用：把每张的分数列出来。"""
    return [(str(path), noise_score(path)) for path in (paths or [])]


# ---------------------------------------------------------------------------
# 参考图优选（2026-12-06）
# pick_cleanest 只看「有没有促销贴图」，但即梦要的是**能看清商品**的参考图。
# 买家秀反馈「生出来的完全是别的衣服」时，很多时候参考图是远景/侧身/半身，
# 细节糊在里面，图生图就把衣服重画了。所以再加一层打分：
#   1. 白底占比（外圈近白像素比例）——白底/平铺图最干净，背景不会污染；
#   2. 主体占比（非白像素比例）——太小=人很小看不清，太大=特写看不到版型；
#   3. 画幅比例——3:4 竖向最贴近商品图习惯，方图/横幅次之；
#   4. 贴图噪声（沿用 noise_score）——促销字压在图上的直接扣分。
# 全部是 Pillow 统计量，几百毫秒，不需要模型。
WHITE_LEVEL = 236          # RGB 三通道都 ≥ 这个值算「近白」
IDEAL_SUBJECT = 0.42       # 主体占画面四成左右最合适（整件衣服基本在画面里）
MIN_SUBJECT = 0.15         # 低于这个基本就是「纯品牌字样的白底占位图」，不能当参考
MAX_NOISE = 1.5            # 有人物的图：促销贴图重（大字/横幅）的不能当参考
# 没人物的图放宽：印花 T 恤的图案/褶皱本身边缘就多，会被 noise_score 算成 2.4~2.6，
# 以前按 1.5 一刀切，导致「唯一能用的白底平铺图」被误判成促销图丢掉（2026-12-06 实测）。
MAX_NOISE_NOBODY = 3.2
PERSON_SKIN = 0.03         # 皮肤像素占比超过这个就当「画面里有人」

# 经典 RGB 肤色判定。实测（2026-12-06）：带模特的商品主图 9%–14%，
# 纯白底/平铺/品牌占位图 0%–1%，3% 能干净分开「有人」和「没人」。
def _is_skin(r: int, g: int, b: int) -> bool:
    return (r > 95 and g > 40 and b > 20
            and max(r, g, b) - min(r, g, b) > 15
            and abs(r - g) > 15 and r > g and r > b)


def _skin_share(small) -> float:
    height = small.size[1]
    ok = total = 0
    for y in range(height):
        for x in range(small.size[0]):
            red, green, blue = small.getpixel((x, y))
            total += 1
            if _is_skin(red, green, blue):
                ok += 1
    return ok / max(1, total)


_REF_CACHE = {}


def reference_score(path) -> dict:
    """给「当参考图」这件事打分，越大越好。读不了图/不可用返回 score=-1。

    除干净度外还判「画面里有没有人」：图生图里脸是参考图给的（提示词压不过），
    用带模特（尤其外模）的主图当参考，出图一定会继承那张脸。

    产线 resolve_main_image 现在也走这里，而它会被 tick 的自愈循环反复调用，
    所以和 noise_score 一样按「路径+大小+修改时间」缓存。
    """
    try:
        stat = Path(str(path)).stat()
        stamp = (int(stat.st_mtime), stat.st_size)
    except OSError:
        stamp = None
    cached = _REF_CACHE.get(str(path)) if stamp else None
    if cached and cached[0] == stamp:
        return dict(cached[1])
    info = _reference_score_uncached(path)
    if stamp:
        _REF_CACHE[str(path)] = (stamp, dict(info))
    return info


def _reference_score_uncached(path) -> dict:
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return {"score": -1.0, "why": "没有 Pillow"}
    try:
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            if width < 200 or height < 200:
                return {"score": -1.0, "why": f"分辨率太小 {width}x{height}"}
            small = rgb.resize((max(1, width // 4), max(1, height // 4)))
            pixels = list(small.getdata())
            total = max(1, len(pixels))
            white = sum(1 for (r, g, b) in pixels
                        if r >= WHITE_LEVEL and g >= WHITE_LEVEL and b >= WHITE_LEVEL)
            white_share = white / total
            subject = 1.0 - white_share
            # 外圈边框的白占比：白底图应该很高，实景图接近 0
            border = []
            bw, bh = small.size
            for x in range(bw):
                border.append(small.getpixel((x, 0)))
                border.append(small.getpixel((x, bh - 1)))
            for y in range(bh):
                border.append(small.getpixel((0, y)))
                border.append(small.getpixel((bw - 1, y)))
            border_white = sum(1 for (r, g, b) in border
                               if r >= WHITE_LEVEL and g >= WHITE_LEVEL and b >= WHITE_LEVEL)
            border_share = border_white / max(1, len(border))
            ratio = height / max(1, width)
            ratio_fit = max(0.0, 1.0 - abs(ratio - 1.33) / 0.9)     # 3:4 ≈ 1.33
            subject_fit = max(0.0, 1.0 - abs(subject - IDEAL_SUBJECT) / 0.55)
            noise = float(noise_score(path))
            skin = sum(1 for (r, g, b) in pixels if _is_skin(r, g, b)) / total
            # 图案/印花占比：画面中部的彩色像素比例。同一款商品常同时给「正面印花白底图」和
            # 「背面纯色白底图」，两者干净度几乎一样（实测 0.8207 vs 0.82），但只有正面能看清
            # 图案——用背面图当参考，出图会变成一件没有印花的纯色衣服（2026-12-06 实测）。
            middle_top, middle_bottom = int(bh * 0.25), int(bh * 0.75)
            middle_left, middle_right = int(bw * 0.2), int(bw * 0.8)
            colored = counted = 0
            for y in range(middle_top, middle_bottom):
                row = y * bw
                for x in range(middle_left, middle_right):
                    red, green, blue = pixels[row + x]
                    counted += 1
                    if max(red, green, blue) > 70 and max(red, green, blue) - min(red, green, blue) > 60:
                        colored += 1
            pattern = colored / max(1, counted)
    except Exception as error:  # noqa: BLE001
        return {"score": -1.0, "why": f"读图失败：{str(error)[:60]}"}
    person = skin >= PERSON_SKIN
    person_note = ("画面里有人（皮肤占比 %.0f%%）" % (skin * 100)) if person else "画面里没有人"
    # 近乎单色/全黑全白的坏图（采集偶尔会抓到占位图）：取 5 个采样点的颜色差异判断
    sample = [small.getpixel((x, y)) for x, y in (
        (1, 1), (small.size[0] - 2, 1), (1, small.size[1] - 2),
        (small.size[0] - 2, small.size[1] - 2), (small.size[0] // 2, small.size[1] // 2))]
    spread = max(max(pixel) for pixel in sample) - min(min(pixel) for pixel in sample)
    if spread < 12:
        return {"score": -1.0, "white": round(white_share, 3),
                "border_white": round(border_share, 3), "subject": round(subject, 3),
                "ratio": round(ratio, 2), "noise": round(noise, 3),
                "skin": round(skin, 4), "person": person,
                "size": f"{width}x{height}",
                "why": "近乎纯色/空白图（采集到的坏图），不能当参考"}
    # 淘宝每个商品会带一张「纯品牌字样的白底图」（如 800x800 的 BASIC HOUSE logo 图）：
    # 边框全白、主体只剩 5%，如果不排除，它会被当成「最干净的白底图」选成参考——
    # 即梦照着这张画，出来的当然完全是别的衣服（2026-12-06 实测确认过这张图长什么样）。
    if subject < MIN_SUBJECT:
        return {"score": -1.0, "white": round(white_share, 3),
                "border_white": round(border_share, 3), "subject": round(subject, 3),
                "ratio": round(ratio, 2), "noise": round(noise, 3),
                "skin": round(skin, 4), "person": person,
                "size": f"{width}x{height}",
                "why": f"几乎空白/纯文字占位图（主体 {subject:.0%}），不能当参考"}
    noise_limit = MAX_NOISE if person else MAX_NOISE_NOBODY
    if noise > noise_limit:
        return {"score": -1.0, "white": round(white_share, 3),
                "border_white": round(border_share, 3), "subject": round(subject, 3),
                "ratio": round(ratio, 2), "noise": round(noise, 3),
                "skin": round(skin, 4), "person": person,
                "size": f"{width}x{height}",
                "why": f"促销贴图太重（噪声 {noise:.2f}），不能当参考"}
    clean_fit = 1.0 / (1.0 + max(0.0, noise))
    # 图案加分：同款常同时有「正面印花白底图」和「背面纯色白底图」，干净度几乎一样，
    # 但用背面图会生成一件没有印花的纯色衣服，所以中部的彩色占比要明显加权。
    pattern_fit = min(1.0, pattern / 0.06)
    score = (0.42 * border_share + 0.23 * subject_fit
             + 0.15 * ratio_fit + 0.20 * clean_fit
             + 0.14 * pattern_fit)
    return {"score": round(score, 4), "white": round(white_share, 3),
            "border_white": round(border_share, 3), "subject": round(subject, 3),
            "ratio": round(ratio, 2), "noise": round(noise, 3),
            "skin": round(skin, 4), "person": person, "pattern": round(pattern, 4),
            "size": f"{width}x{height}",
            "why": ("白底图" if border_share >= 0.6 else
                    "浅色背景" if border_share >= 0.3 else "实景/模特图") + "，" + person_note
                   + (f"，有图案（{pattern:.1%} 彩色）" if pattern >= 0.01 else "，纯色/无图案")}


def rank_references(paths) -> list[dict]:
    """把候选按「当参考图的合适度」排好序：[{path, score, why, ...}]。

    score < 0 的是**不可用**的（纯文字占位图 / 促销贴图太重），排在最后。
    同样可用时「画面里没有人」的排在前面：图生图会继承参考图里的脸。
    """
    rows = []
    for path in (paths or []):
        full = Path(str(path))
        if not full.is_file() or full.suffix.lower() not in ("", ".jpg", ".jpeg", ".png", ".webp"):
            continue
        info = reference_score(full)
        info["path"] = str(full)
        rows.append(info)
    rows.sort(key=lambda row: (row.get("score", -1), not row.get("person", False)), reverse=True)
    return rows


def pick_reference(paths):
    """首选参考图：**没人物的白底/平铺图**优先，其次是人物占比最少的，最后才退回最干净的。

    全是不可用（品牌占位图 / 贴图太多）时返回 None，让调用方自己决定兜底。
    """
    rows = rank_references(paths)
    usable = [row for row in rows if row.get("score", -1) > 0]
    if not usable:
        return None
    nobody = [row for row in usable if not row.get("person")]
    if nobody:
        return Path(nobody[0]["path"])
    # 都带人：皮肤占比最少的（通常是背影/远景/局部），尽量少继承那张脸
    best = min(usable, key=lambda row: row.get("skin", 1.0))
    return Path(best["path"])




if __name__ == "__main__":  # 手工核对：python -m contentops.image_clean <目录或图片...>
    import sys

    targets = [Path(arg) for arg in sys.argv[1:]]
    for target in targets:
        files = sorted(p for p in target.iterdir() if p.is_file()) if target.is_dir() else [target]
        files = [p for p in files if p.suffix.lower() in ("", ".jpg", ".jpeg", ".png", ".webp")]
        print(f"== {target}")
        for path, score in describe(files):
            print(f"   {score:>7.4f}  {Path(path).name[:60]}")
        best = pick_cleanest(files)
        print(f"   → 选 {Path(best).name[:60] if best else '无'}")
