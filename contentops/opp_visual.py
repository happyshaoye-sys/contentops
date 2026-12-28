"""商机风格辅助证据。仅用同店同款主图，图片信号不能独立确定穿搭风格。"""
from __future__ import annotations

import colorsys
import json
import os
import re
from functools import lru_cache
from statistics import median

from PIL import Image, ImageStat

from . import db


def _bands(values):
    # 多条平行、间距近似的对比边缘，避免把单个门襟、领口识别成整件条纹。
    edges = []
    for i in range(2, len(values)):
        if abs(values[i] - values[i - 2]) > 28 and (not edges or i - edges[-1] >= 3):
            edges.append(i)
    gaps = [b - a for a, b in zip(edges, edges[1:])]
    return len(gaps) >= 4 and max(gaps) <= min(gaps) * 2


def describe(image):
    """取中央衣身区域。高离散度的拼图、复杂背景不推断主色。"""
    patch = image.convert("RGB").resize((128, 128)).crop((40, 46, 88, 94))
    stats = ImageStat.Stat(patch)
    features, colors = [], []
    mono = patch.convert("L")
    if max(stats.stddev) > 20:
        axes = [list(mono.resize(size, Image.Resampling.BOX).getdata()) for size in [(1, 48), (48, 1)]]
        bands = sum(_bands(axis) for axis in axes)
        if bands:
            features.append("格纹" if bands == 2 else "条纹")
    if max(stats.stddev) <= 37:
        rgb = stats.median
        hue, saturation, value = colorsys.rgb_to_hsv(*rgb)
        if value < 53:
            colors.append("黑色")
        elif saturation < .12:
            colors.append("灰色" if value < 195 else "米白" if rgb[0] - rgb[2] > 9 else "白色")
        elif hue < .04 or hue > .93:
            colors.append("粉色" if value >= 170 and saturation < .5 else "红色")
        elif hue < .16:
            colors.append("米白" if value > 183 and saturation < .24 else "棕色" if value < 180 else "暖色")
        elif .23 < hue < .47:
            colors.append("绿色")
        elif .52 < hue < .7:
            colors.append("蓝色")
        if saturation < .18:
            features.append("低饱和")
        if median(rgb) < 90:
            features.append("深色")
        elif median(rgb) > 180:
            features.append("浅色")
    return {"colors": colors, "features": features} if colors or features else {}


_CACHE = None
_DIRTY = False


def _load_cache():
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.loads((db.DATA / "tmp" / "opp_visual_cache.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _CACHE = {}
    return _CACHE


def _save_cache():
    global _DIRTY
    if not _DIRTY or _CACHE is None:
        return
    try:
        folder = db.DATA / "tmp"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "opp_visual_cache.json"
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(_CACHE, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, target)
        _DIRTY = False
    except OSError:
        pass


@lru_cache(maxsize=4096)
def _read(folder, stamp):
    # 2026-12-28：一次商机清单 60 行 × 50 件 → 冷启动读 2000+ 张图要 34 秒，商机页第一次切过去直接卡死。
    # 把算过的图片证据按 (文件夹, manifest mtime) 落盘缓存，重启后仍可用；图片一变 mtime 就失效重算。
    global _DIRTY
    cache = _load_cache()
    hit = cache.get(str(folder))
    if isinstance(hit, dict) and hit.get("stamp") == stamp:
        return hit.get("data") or {}
    data = _compute_read(folder)
    cache[str(folder)] = {"stamp": stamp, "data": data}
    _DIRTY = True
    return data


def _compute_read(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8-sig"))
    if str(manifest.get("product_id")) != folder.name or manifest.get("shop_id") != folder.parent.name:
        return {}
    for asset in manifest.get("assets") or []:
        digest = str(asset.get("sha256") or "")
        if asset.get("asset_type") != "商品主图" or not re.fullmatch("[a-f0-9]{64}", digest):
            continue
        try:
            with Image.open(folder / digest) as image:
                w, h = image.size
                if min(w, h) < 260 or w * h > 24_000_000 or not .56 <= w / h <= 1.15:
                    continue
                image.draft("RGB", (128, 128))
                evidence = describe(image)
                if evidence:
                    return {**evidence, "source": digest}
        except (OSError, ValueError, Image.DecompressionBombError):
            continue
    return {}


def lookup(shop_id, item_id):
    if not re.fullmatch(r"[\w-]+", shop_id) or not re.fullmatch("[0-9]{6,20}", item_id):
        return {}
    folder = db.DATA / "browser-materials" / shop_id / item_id
    try:
        return _read(folder, (folder / "manifest.json").stat().st_mtime_ns)
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def collect(shop_id, rows):
    """写台账前按商品去重，避免反复读图以及占用 SQLite 写锁。"""
    ids = {str(item.get("id", "")) for row in rows if isinstance(row, dict)
           for item in (row.get("panel_items") or row.get("items") or [])
           if isinstance(item, dict) and not item.get("reported")}
    result = {pid: info for pid in ids if (info := lookup(shop_id, pid))}
    _save_cache()
    return result
