# -*- coding: utf-8 -*-
"""出图后「盖脸」：确定性画一块浅驼色色块，不靠模型碰运气。

为什么要这个模块（2026-12-06 结论）：
    「涂鸦风」在提示词里试了三版，越调越糟，根因是**让模型同时做两件互相打架的事**：
    既要画面有场景/动作/光，又要精确地在脸上画满手绘笔触。模型只能二选一，
    于是 v3 出来的是「没有背景、没有动作、没有光」的棚拍立正图（对照贴纸档很明显）。
    而贴纸能成，是因为「贴一张贴纸」是简单物体。

    所以改成：出图时**完全不管脸**（和 face 档同一条提示词），
    图出来后由这里用代码把脸盖掉。位置、范围、颜色、嘴盖不盖全是参数，可复现。

脸怎么定位：
    1. 装了 opencv → Haar 正脸检测（准，推荐）：pip install opencv-python-headless
    2. 没装 → 纯 Pillow 肤色连通块兜底（够用但不稳，可能连带涂到手/脖子）
"""
from __future__ import annotations

from pathlib import Path

DEFAULT_COLOR = (0xE3, 0xD5, 0xBE)      # 暖米色，和提示词里那个口径一致
DEFAULT_GROW = 0.12                     # 左右外扩比例
DEFAULT_GROW_TOP = 0.0                  # 顶部默认不外扩（别把头发和背景圈进去）
DEFAULT_GROW_BOTTOM = 0.35              # 下缘额外外扩（盖嘴/下巴就调这个）

# YuNet 模型（比 Haar 准得多，强烈建议放一份）：下载后放到这个路径即可自动启用
#   https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
YUNET_MODEL = Path(__file__).resolve().parents[1] / "data" / "models" / "face_detection_yunet_2023mar.onnx"

# 检测结果合理性区间：Haar 在纹理背景上会报出「整张图大的假框」，
# 2026-12-06 实测第 2/4 张的椭圆直接盖满画面。超出的直接丢掉。
MIN_FACE_AREA = 0.004       # 小于画面 0.4% 多半是噪点
MAX_FACE_AREA = 0.22        # 大于 22% 不可能是这张脸（半身构图下脸约 3%~10%）
MIN_FACE_RATIO = 0.60       # 宽/高
MAX_FACE_RATIO = 1.60
MAX_FACE_CENTER_Y = 0.62    # 脸的纵向中心不会掉到画面下半部


# --------------------------------------------------------------- 脸框检测
# cv2 不可用的原因：给 CLI/日志显示，避免「以为走了 opencv，其实退回了启发式」
_CV2_NOTE = ""


def _faces_cv2(image):
    """opencv Haar 正脸检测。返回 (x,y,w,h) 列表；cv2 不可用返回 None。"""
    global _CV2_NOTE                     # noqa: PLW0603
    _CV2_NOTE = ""
    try:
        import cv2                       # noqa: PLC0415
        import numpy as np               # noqa: PLC0415
    except Exception as error:           # noqa: BLE001
        _CV2_NOTE = f"没装 opencv（{error}）"
        return None
    try:
        # OpenCV 4.x：cv2.data.haarcascades；5.x 里 cv2.data 可能没了，退回自己找 wheel 内的 data 目录
        base = getattr(getattr(cv2, "data", None), "haarcascades", "") or ""
        if not base:
            candidate = Path(cv2.__file__).resolve().parent / "data"
            base = (str(candidate) + "/") if candidate.is_dir() else ""
        cascade_file = Path(base) / "haarcascade_frontalface_default.xml"
        if not base or not cascade_file.is_file():
            _CV2_NOTE = f"找不到 Haar 模型文件（{cascade_file}），可能是 OpenCV 版本差异"
            return None
        cascade = cv2.CascadeClassifier(str(cascade_file))
        if cascade.empty():
            _CV2_NOTE = "CascadeClassifier 加载失败"
            return None
        gray = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        # minSize 按画面比例给：固定 40px 在 1728x2304 的图上会放进大量小假框
        side = max(40, int(min(image.size) * 0.08))
        found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=6, minSize=(side, side))
        return [tuple(int(value) for value in row) for row in found]
    except Exception as error:           # noqa: BLE001
        _CV2_NOTE = f"opencv 检测异常（{error}）"
        return None


def _faces_skin(image):
    """纯 Pillow 兜底：肤色连通块里挑最像「上半张脸」的那一块。"""
    from PIL import Image, ImageFilter  # noqa: PLC0415
    from .image_clean import _is_skin   # noqa: PLC0415

    width, height = image.size
    scale = 320.0 / max(1, width)
    small = image.convert("RGB").resize((max(1, int(width * scale)), max(1, int(height * scale))))
    sw, sh = small.size
    mask = Image.new("L", (sw, sh), 0)
    pixels, source = mask.load(), small.load()
    for y in range(sh):
        for x in range(sw):
            if _is_skin(*source[x, y]):
                pixels[x, y] = 255
    # 闭运算：补上眼睛/嘴唇/头发造成的空隙，否则连通块会被五官切成几段
    mask = mask.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7))
    mask = mask.filter(ImageFilter.MaxFilter(5))

    data = mask.load()
    seen = bytearray(sw * sh)
    best = None
    for y in range(sh):
        for x in range(sw):
            if data[x, y] < 128 or seen[y * sw + x]:
                continue
            stack, seen[y * sw + x] = [(x, y)], 1
            count = 0
            min_x = max_x = x
            min_y = max_y = y
            while stack:
                cx, cy = stack.pop()
                count += 1
                min_x, max_x = min(min_x, cx), max(max_x, cx)
                min_y, max_y = min(min_y, cy), max(max_y, cy)
                for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                    if 0 <= nx < sw and 0 <= ny < sh and not seen[ny * sw + nx] \
                            and data[nx, ny] >= 128:
                        seen[ny * sw + nx] = 1
                        stack.append((nx, ny))
            box_w, box_h = max_x - min_x + 1, max_y - min_y + 1
            if count < (sw * sh) * 0.004 or box_w < 12 or box_h < 12:
                continue
            upright = min(1.6, box_h / max(1, box_w)) / 1.6
            centered = 1.0 - abs(((min_x + max_x) / 2.0) / sw - 0.5)
            upper = 1.0 - ((min_y + max_y) / 2.0) / sh
            score = upright * 1.2 + centered * 0.8 + upper * 1.6
            if best is None or score > best[0]:
                best = (score, (min_x, min_y, box_w, box_h))
    if best is None:
        return []
    x, y, w, h = best[1]
    factor = width / float(sw)
    return [(int(x * factor), int(y * factor), int(w * factor), int(h * factor))]


def _faces_yunet(image):
    """YuNet 检测（OpenCV 自带 DNN 人脸检测，比 Haar 准）。没有模型文件返回 None。"""
    global _CV2_NOTE                     # noqa: PLW0603
    try:
        import cv2                       # noqa: PLC0415
        import numpy as np               # noqa: PLC0415
    except Exception:                    # noqa: BLE001
        return None
    if not YUNET_MODEL.is_file():
        return None
    try:
        func = getattr(cv2, "FaceDetectorYN_create", None) or getattr(
            cv2, "FaceDetectorYN", None)
        if func is None:
            _CV2_NOTE = "这个 opencv 版本没有 FaceDetectorYN"
            return None
        width, height = image.size
        detector = func(str(YUNET_MODEL), "", (width, height), 0.7, 0.3, 5000)
        detector.setInputSize((width, height))
        _, rows = detector.detect(np.array(image.convert("RGB")))
        if rows is None:
            return []
        return [(int(row[0]), int(row[1]), int(row[2]), int(row[3])) for row in rows]
    except Exception as error:           # noqa: BLE001
        _CV2_NOTE = f"YuNet 异常（{error}）"
        return None


def _sane(box, size) -> bool:
    """排除「整张图大的假脸框」和各种畸形框。"""
    x, y, w, h = box
    width, height = size
    if w <= 0 or h <= 0 or width <= 0 or height <= 0:
        return False
    area = (w * h) / float(width * height)
    if not (MIN_FACE_AREA <= area <= MAX_FACE_AREA):
        return False
    ratio = w / float(h)
    if not (MIN_FACE_RATIO <= ratio <= MAX_FACE_RATIO):
        return False
    if (y + h / 2.0) / float(height) > MAX_FACE_CENTER_Y:
        return False
    return True


def _iou(first, second) -> float:
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    left, top = max(ax, bx), max(ay, by)
    right, bottom = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if right <= left or bottom <= top:
        return 0.0
    inter = (right - left) * (bottom - top)
    return inter / float(aw * ah + bw * bh - inter)


def _nms(boxes, threshold=0.35):
    """同一张脸可能被检出多次，留最大的那个。"""
    kept = []
    for box in sorted(boxes, key=lambda item: item[2] * item[3], reverse=True):
        if all(_iou(box, other) < threshold for other in kept):
            kept.append(box)
    return kept


def find_faces(image):
    """返回 (脸框列表, 方法名)。

    顺序：YuNet（最准）→ Haar → 肤色兜底；每一档结果都要过 `_sane` 合理性过滤 + NMS。
    方法名里带上「检出几个 / 过滤掉几个」，方便一眼看出是不是又被假框骗了。
    """
    raw = _faces_yunet(image)
    method = "yunet"
    if raw is None:
        raw = _faces_cv2(image)
        method = "haar"
    if raw is None:
        raw = _faces_skin(image)
        method = "skin-heuristic" + (f"（{_CV2_NOTE}）" if _CV2_NOTE else "")

    sane = [box for box in raw if _sane(box, image.size)]
    kept = _nms(sane)
    detail = f"{method} 检出{len(raw)}→合格{len(sane)}→留{len(kept)}"
    return kept, detail


# --------------------------------------------------------------- 画色块
def _expand(box, size, grow=DEFAULT_GROW, grow_bottom=DEFAULT_GROW_BOTTOM, grow_top=None):
    """按脸框外扩。顶部默认**不外扩**——第一版四周等比外扩，结果头顶的头发和背景
    被一起圈进色块里，盖出来像一张大脸罩（2026-12-06 实测）。只在左右和下缘放。"""
    x, y, w, h = box
    pad_x = int(w * grow)
    pad_top = int(h * (DEFAULT_GROW_TOP if grow_top is None else grow_top))
    pad_bottom = int(h * grow_bottom)
    width, height = size
    left = max(0, x - pad_x)
    top = max(0, y - pad_top)
    right = min(width, x + w + pad_x)
    bottom = min(height, y + h + pad_bottom)
    return (left, top, right - left, bottom - top)


def paint(image, box, color=DEFAULT_COLOR, style="scribble", seed=0, feather=3):
    """把 box 区域涂成 color：椭圆遮罩 + 可选叠涂笔触。

    笔触要点（2026-12-06 第二版）：第一版颜色只抖动 ±12，叠在米白衣服上几乎看不出，
    像镜头糊了而不是"手涂过"。所以改成深浅交替、笔更粗更密，边缘也收窄（feather 6→3）。
    """
    from PIL import Image, ImageDraw, ImageFilter   # noqa: PLC0415

    base = image.convert("RGB")
    x, y, w, h = box
    mask = Image.new("L", base.size, 0)
    ImageDraw.Draw(mask).ellipse([x, y, x + w, y + h], fill=255)
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(feather))

    layer = Image.new("RGB", base.size, color)
    if style == "scribble":
        import random                  # noqa: PLC0415
        random.seed(seed)
        draw = ImageDraw.Draw(layer)
        # 深浅交替：约 2/3 比底色深一档、1/3 略浅，叠起来才像马克笔来回涂
        for _ in range(max(26, int((w * h) / 4500))):
            shift = random.randint(-34, 26)
            tone = tuple(max(0, min(255, channel + shift)) for channel in color)
            sx, sy = x + random.randint(0, max(1, w)), y + random.randint(0, max(1, h))
            length = random.uniform(w * 0.55, w * 1.25)
            angle = random.uniform(-0.5, 0.5)
            ex = sx + length * (1 if random.random() > 0.45 else -1)
            draw.line([sx, sy, ex, sy + length * angle], fill=tone,
                      width=max(4, int(h * random.uniform(0.05, 0.10))))
        layer = layer.filter(ImageFilter.GaussianBlur(0.8))
    return Image.composite(layer, base, mask)


def cover_image(image, color=DEFAULT_COLOR, grow=DEFAULT_GROW,
                grow_bottom=DEFAULT_GROW_BOTTOM, style="scribble", grow_top=None):
    """在内存里给所有检出的脸盖色块。返回 (新图, 方法, 盖了几张脸)。"""
    faces, method = find_faces(image)
    out = image
    for index, box in enumerate(faces):
        out = paint(out, _expand(box, image.size, grow, grow_bottom, grow_top),
                    color=color, style=style, seed=index)
    return out, method, len(faces)


def cover_file(path, color=DEFAULT_COLOR, grow=DEFAULT_GROW,
               grow_bottom=DEFAULT_GROW_BOTTOM, style="scribble", out_path=None,
               grow_top=None):
    """给一张图盖脸并**原地覆盖**（或写到 out_path）。

    返回 (ok, 说明)。检不到脸时返回 ok=False，**不改动原图**——
    宁可留一张露脸的图让人发现，也不要盖错地方（比如糊到衣服上）。
    """
    from PIL import Image              # noqa: PLC0415

    source = Path(str(path))
    try:
        with Image.open(source) as image:
            image.load()
            covered, method, count = cover_image(image, color=color, grow=grow,
                                                 grow_bottom=grow_bottom, style=style,
                                                 grow_top=grow_top)
            if not count:
                return False, f"没检测到脸（{method}）"
            target = Path(str(out_path)) if out_path else source
            covered.save(target, quality=95)
            return True, f"{method} 盖了 {count} 张脸"
    except Exception as error:         # noqa: BLE001
        return False, f"盖脸失败：{str(error)[:120]}"


__all__ = ["cover_file", "cover_image", "find_faces", "paint",
           "DEFAULT_COLOR", "DEFAULT_GROW", "DEFAULT_GROW_BOTTOM"]
