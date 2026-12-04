"""图像相似度：给「风格型商机」找一个可比对的抓手。

平台对提报的硬要求之一是「**商品图片与商机图样的样式属于相同风格、特征**」，
纯标题匹配对「西部旷野风 / 朋克诗意风」这类商机无能为力，所以这里算一层图像相似度。

口径（诚实说明）：不是语义级 CLIP，而是**颜色 + 明暗 + 构图指纹**三个维度：
  - `color`：HSV 色调直方图余弦相似度（同色系靠前）
  - `tone` ：明度/饱和度分布（亮调/暗调/冷调）
  - `shape`：dHash 汉明距离（版式构图接近程度）
加权后给 0~1 的分数，`>= 0.62` 视为「风格可能相近」，只用于**排序 + 人工确认**，
不拿来自动提报。

走 Pillow（项目里压图已经在用），取不到图就返回 None，绝不阻塞主流程。
"""

from __future__ import annotations

import io
import math
import urllib.request
from pathlib import Path


def _load(url_or_path: str, timeout: int = 12):
    """取图 → PIL.Image（RGB）。取不到返回 None。"""
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return None
    text = str(url_or_path or "").strip()
    if not text:
        return None
    try:
        if text.startswith(("http://", "https://")):
            request = urllib.request.Request(text, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Referer": "https://qn.taobao.com/"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read()
            image = Image.open(io.BytesIO(payload))
        else:
            path = Path(text)
            if not path.is_file():
                return None
            image = Image.open(path)
        return image.convert("RGB")
    except Exception:  # noqa: BLE001
        return None


def _color_profile(image) -> list[float]:
    """HSV 色调直方图（24 桶）+ 明度/饱和度均值 → 归一化向量。"""
    from PIL import Image
    small = image.resize((96, 96))
    hsv = small.convert("HSV")
    pixels = list(hsv.getdata())
    hue_bins = [0.0] * 24
    sat_sum = 0.0
    val_sum = 0.0
    for hue, sat, val in pixels:
        hue_bins[min(23, int(hue / 256 * 24))] += 1.0
        sat_sum += sat
        val_sum += val
    total = float(len(pixels)) or 1.0
    hue_bins = [value / total for value in hue_bins]
    vector = hue_bins + [sat_sum / total / 255.0, val_sum / total / 255.0]
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def _dhash(image, size: int = 8) -> str:
    small = image.convert("L").resize((size + 1, size))
    pixels = list(small.getdata())
    bits = []
    for row in range(size):
        for col in range(size):
            left = pixels[row * (size + 1) + col]
            right = pixels[row * (size + 1) + col + 1]
            bits.append("1" if left > right else "0")
    return "".join(bits)


def _hamming(a: str, b: str) -> int:
    return sum(1 for left, right in zip(a, b) if left != right)


def similarity(left_url: str, right_url: str) -> dict | None:
    """两张图的相似度（0~1）+ 分项，取不到图返回 None。"""
    left = _load(left_url)
    right = _load(right_url)
    if left is None or right is None:
        return None
    left_vec, right_vec = _color_profile(left), _color_profile(right)
    cosine = sum(a * b for a, b in zip(left_vec, right_vec))
    color_score = max(0.0, min(1.0, cosine))
    distance = _hamming(_dhash(left), _dhash(right))
    shape_score = max(0.0, 1.0 - distance / 40.0)
    # 色调占大头：平台判「风格」首先看颜色与调性，构图只作参考
    score = round(0.68 * color_score + 0.32 * shape_score, 3)
    return {"score": score, "color": round(color_score, 3), "shape": round(shape_score, 3),
            "hamming": distance,
            "same_style": score >= 0.62}


def rank_by_image(cover_url: str, products: list[dict], limit: int = 5,
                  *, title_key: str = "title", url_key: str = "image") -> list[dict]:
    """拿商机图样给一批商品按图像相似度排序（取不到图的跳过）。"""
    scored = []
    for product in products:
        image_url = str(product.get(url_key) or "")
        if not image_url:
            continue
        result = similarity(cover_url, image_url)
        if result is None:
            continue
        scored.append({**product, **result})
    scored.sort(key=lambda row: row["score"], reverse=True)
    return scored[:limit]
