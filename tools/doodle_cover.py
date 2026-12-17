# -*- coding: utf-8 -*-
"""给已经出好的买家秀图「后期涂脸」：确定性画色块，不靠模型运气。

为什么有这个工具（2026-12-06）：
    「涂鸦风」在提示词里试了三版，越调越糟——v1 露眼、v2 露嘴、v3 人整个消失、
    色块跑到胸口衣服上。结论：**别让扩散模型去画「手绘叠涂笔触」**，
    它擅长的是简单几何物体；而我们要的其实是「脸被一块浅驼色盖住」这个结果。

    所以改由代码来画：位置、范围、颜色、嘴巴盖不盖，全部可参数化、可复现。

怎么定位脸：
    1. 装了 opencv 就用 Haar 正脸检测（最准，强烈建议）：
           D:\\python\\python.exe -m pip install opencv-python-headless
    2. 没装就退回纯 Pillow 的「肤色连通块」启发式（够用但不稳，手上/脖子可能被连带）。

用法：
    # 单张
    python tools/doodle_cover.py 图.jpg
    # 多张 / 整个目录（只处理 jpg/png）
    python tools/doodle_cover.py 图1.jpg 图2.jpg
    python tools/doodle_cover.py "\\\\10.1.22.253\\...\\B1476F57452-1089886587237"

    # 常用参数
    --out  输出目录（默认原图旁边，文件名加 _doodle 后缀）
    --color #E3D5BE      色块颜色
    --grow 0.12          以脸框为基准向外扩的比例（左右上）
    --grow-bottom 0.35   下缘单独扩更多（**要把嘴和下巴盖住就调这个**）
    --style scribble|solid   scribble=叠涂笔触（像手绘），solid=纯色块
    --dry                只打印检测到的脸框，不写文件（先看定位准不准）
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

IMAGE_SUFFIX = {".jpg", ".jpeg", ".png", ".webp"}

DEFAULT_COLOR = (0xE3, 0xD5, 0xBE)     # 暖米色，和提示词里那个口径一致


# --------------------------------------------------------------- 脸框检测
def _faces_cv2(image):
    """opencv Haar 正脸检测；返回 [(x, y, w, h), ...]，没装 cv2 返回 None。"""
    try:
        import cv2                      # noqa: PLC0415
        import numpy as np              # noqa: PLC0415
    except Exception:                   # noqa: BLE001
        return None
    try:
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            return None
        rgb = np.array(image.convert("RGB"))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                         minSize=(40, 40))
        return [tuple(int(value) for value in row) for row in found]
    except Exception:                   # noqa: BLE001
        return None


def _faces_skin(image):
    """纯 Pillow 兜底：肤色连通块里挑最像「上半张脸」的那一块。

    复用 image_clean._is_skin（同一个判定口径，别维护两份）。
    """
    from PIL import ImageFilter       # noqa: PLC0415
    from contentops.image_clean import _is_skin   # noqa: PLC0415

    width, height = image.size
    scale = 320.0 / max(1, width)
    small = image.convert("RGB").resize((max(1, int(width * scale)),
                                         max(1, int(height * scale))))
    sw, sh = small.size
    mask = Image.new("L", (sw, sh), 0)
    pixels = mask.load()
    source = small.load()
    for y in range(sh):
        for x in range(sw):
            if _is_skin(*source[x, y]):
                pixels[x, y] = 255
    # 闭运算：把眼睛/嘴唇/头发间隙补上，否则连通块会被五官切断
    mask = mask.filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.MinFilter(7))
    mask = mask.filter(ImageFilter.MaxFilter(5))

    seen = bytearray(sw * sh)
    best = None
    data = mask.load()
    for y in range(sh):
        for x in range(sw):
            if data[x, y] < 128 or seen[y * sw + x]:
                continue
            stack = [(x, y)]
            seen[y * sw + x] = 1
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
            # 脸：偏上、竖长、别太扁也别横铺满整张图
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


def find_faces(image):
    """返回 (脸框列表, 用了哪种方法)。"""
    faces = _faces_cv2(image)
    if faces:
        return faces, "opencv"
    if faces == []:
        # cv2 装了但没检测到：宁可报错也别用启发式乱涂
        return [], "opencv(未检出)"
    return _faces_skin(image), "skin-heuristic"


# --------------------------------------------------------------- 画色块
def _patch_mask(size, box, feather):
    """在 size 画布上生成一个边缘略碎的椭圆遮罩。"""
    from PIL import Image, ImageDraw, ImageFilter   # noqa: PLC0415
    x, y, w, h = box
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse([x, y, x + w, y + h], fill=255)
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(feather))
    return mask


def paint(image, box, color=DEFAULT_COLOR, style="scribble", seed=0, feather=6):
    """把 box 区域涂成 color。style=scribble 叠涂笔触，solid 纯色块。"""
    from PIL import Image, ImageDraw, ImageFilter   # noqa: PLC0415

    base = image.convert("RGB")
    mask = _patch_mask(base.size, box, feather)
    x, y, w, h = box

    layer = Image.new("RGB", base.size, color)
    if style == "scribble":
        # 在色块范围内叠一堆歪斜的粗笔触，颜色轻微抖动 → 像手绘马克笔
        random.seed(seed)
        draw = ImageDraw.Draw(layer)
        strokes = max(14, int((w * h) / 9000))
        for _ in range(strokes):
            jitter = random.randint(-12, 12)
            tone = tuple(max(0, min(255, channel + jitter)) for channel in color)
            sx = x + random.randint(0, max(1, w))
            sy = y + random.randint(0, max(1, h))
            length = random.uniform(w * 0.5, w * 1.15)
            angle = random.uniform(-0.45, 0.45)
            ex = sx + length * (1 if random.random() > 0.5 else -1)
            ey = sy + length * angle
            draw.line([sx, sy, ex, ey], fill=tone,
                      width=max(3, int(h * random.uniform(0.035, 0.075))))
        layer = layer.filter(ImageFilter.GaussianBlur(1.2))

    out = Image.composite(layer, base, mask)
    # 遮罩边缘做一点颗粒，避免看起来像贴了张矢量圆
    return out


# --------------------------------------------------------------- CLI
def _expand(box, image_size, grow, grow_bottom):
    x, y, w, h = box
    pad_x = int(w * grow)
    pad_y = int(h * grow)
    pad_bottom = int(h * grow_bottom)
    width, height = image_size
    left = max(0, x - pad_x)
    top = max(0, y - pad_y)
    right = min(width, x + w + pad_x)
    bottom = min(height, y + h + pad_bottom)
    return (left, top, right - left, bottom - top)


def _iter_targets(items):
    for item in items:
        path = Path(item)
        if path.is_dir():
            for child in sorted(path.iterdir()):
                if child.suffix.lower() in IMAGE_SUFFIX:
                    yield child
        elif path.is_file():
            yield path


def main():
    parser = argparse.ArgumentParser(description="出图后涂脸（确定性，不花积分）")
    parser.add_argument("paths", nargs="+", help="图片文件或目录")
    parser.add_argument("--out", default="", help="输出目录（默认原图旁边）")
    parser.add_argument("--color", default="#E3D5BE", help="色块颜色，#RRGGBB")
    parser.add_argument("--grow", type=float, default=0.12, help="左右上外扩比例")
    parser.add_argument("--grow-bottom", type=float, default=0.35, help="下缘外扩比例（盖嘴/下巴）")
    parser.add_argument("--style", choices=("scribble", "solid"), default="scribble")
    parser.add_argument("--dry", action="store_true", help="只打印脸框，不写文件")
    args = parser.parse_args()

    try:
        from PIL import Image           # noqa: PLC0415
    except Exception:                   # noqa: BLE001
        print("没有 Pillow，先 pip install -r requirements.txt")
        return 1

    color = tuple(int(args.color.lstrip("#")[index:index + 2], 16) for index in (0, 2, 4))
    out_dir = Path(args.out) if args.out else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    targets = list(_iter_targets(args.paths))
    if not targets:
        print("没找到图片")
        return 1

    for path in targets:
        try:
            with Image.open(path) as image:
                image.load()
                faces, method = find_faces(image)
                if not faces:
                    print(f"[跳过] {path.name}：没检测到脸（方法 {method}）")
                    continue
                for index, box in enumerate(faces):
                    grown = _expand(box, image.size, args.grow, args.grow_bottom)
                    print(f"[{method}] {path.name} 脸{index + 1}: 原框 {box} → 涂 {grown}")
                    if args.dry:
                        continue
                    image = paint(image, grown, color=color, style=args.style, seed=index)
                if args.dry:
                    continue
                target = (out_dir / f"{path.stem}_doodle{path.suffix}") if out_dir \
                    else path.with_name(f"{path.stem}_doodle{path.suffix}")
                image.save(target, quality=95)
                print(f"        → {target}")
        except Exception as error:      # noqa: BLE001
            print(f"[失败] {path.name}: {error}")
    return 0


# --------------------------------------------------------- 统一到单一实现
# 2026-12-06：出图链路（image_lab._generate_post）已经改成调用 contentops/face_cover.py。
# 这里把本脚本的 find_faces / paint / _expand 重绑定到那份实现，
# 保证「命令行试参数」和「线上自动盖脸」跑的是同一套代码，不会两边走偏。
# 上方那几个本地 def 因此变成遗留死代码（保留不动，避免大改；下次清理时整段删除）。
from contentops import face_cover as _face_cover  # noqa: E402

find_faces = _face_cover.find_faces
paint = _face_cover.paint
_expand = _face_cover._expand


if __name__ == "__main__":
    raise SystemExit(main())
