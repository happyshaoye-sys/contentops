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
