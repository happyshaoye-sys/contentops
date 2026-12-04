"""两个问题一起验：① 素材大师的文案是缓存还是每次生成 ② 主图能不能纯本地读出颜色/纹理。"""

import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow_client as client  # noqa: E402
from contentops import db  # noqa: E402

PRODUCT = "1000006456772"


def check_copy_determinism():
    with db.connect() as connection:
        origin = str(db.get_setting(connection, "buyershow_origin", "") or client.DEFAULT_ORIGIN).rstrip("/")
        token = str(db.get_setting(connection, "buyershow_token", "") or "")
        row = connection.execute(
            "SELECT input_oss_key FROM buyershow_items"
            " WHERE product_id=? AND input_oss_key<>'' ORDER BY updated_at DESC LIMIT 1",
            (PRODUCT,)).fetchone()
    if not token or row is None:
        print("没有 token/oss_key，跳过")
        return
    key = row["input_oss_key"]
    first = client.copy(origin, token, key)
    second = client.copy(origin, token, key)
    same = json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)
    print(f"素材大师 copy 调两次是否完全一致：{same}")
    for index, (left, right) in enumerate(zip(first, second), 1):
        print(f"  [{index}] A: {left['title']}")
        print(f"      B: {right['title']}")
    print()


def read_image_features():
    """纯本地读图：主色 + 明暗 + 纹理密度（不需要任何模型）。"""
    from PIL import Image

    folder = Path("data/browser-materials")
    candidates = list(folder.glob(f"*/{PRODUCT}/*.jpg")) + list(folder.glob(f"*/{PRODUCT}/*.png"))
    if not candidates:
        candidates = list(folder.glob(f"*/{PRODUCT}/*"))
    if not candidates:
        print("本地素材库里没有这张主图")
        return
    path = candidates[0]
    image = Image.open(path).convert("RGB")
    small = image.copy()
    small.thumbnail((160, 160))
    pixels = list(small.getdata())

    def bucket(pixel):
        red, green, blue = pixel
        top = max(pixel)
        low = min(pixel)
        if top - low < 22:
            level = (red + green + blue) // 3
            if level > 205:
                return "白色"
            if level > 150:
                return "浅灰"
            if level > 95:
                return "深灰"
            return "黑色"
        if red >= green >= blue:
            if red - blue > 70:
                return "红棕"
            return "米咖" if (red + green + blue) / 3 > 120 else "棕褐"
        if green >= red >= blue:
            return "橄榄绿" if (red + green + blue) / 3 < 120 else "浅绿"
        if blue >= green >= red:
            return "蓝色"
        return "其他"

    from collections import Counter
    counts = Counter(bucket(pixel) for pixel in pixels)
    total = sum(counts.values())
    top = [(name, round(count * 100 / total)) for name, count in counts.most_common(4)]

    gray = small.convert("L")
    values = list(gray.getdata())
    brightness = sum(values) / len(values)
    # 纹理密度：相邻像素差 > 18 的比例，粗略区分「纯色布面」与「花纱/粗针」
    width = gray.width
    edges = 0
    for index in range(1, len(values)):
        if abs(values[index] - values[index - 1]) > 18:
            edges += 1
    texture = edges * 100 // max(len(values), 1)

    print(f"主图：{path}")
    print(f"  尺寸：{image.size}｜平均亮度：{brightness:.0f}/255")
    print(f"  主色占比：{top}")
    print(f"  纹理密度：{texture}%（>22% 偏花纱/粗针，<12% 偏纯色平整）")
    print()


if __name__ == "__main__":
    check_copy_determinism()
    read_image_features()
