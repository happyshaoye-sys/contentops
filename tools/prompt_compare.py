"""对比：同一商品的两篇，改前 / 改后 提示词长什么样（改后用当前代码真实生成）。"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner  # noqa: E402

PROFILE = {"title": "Basic House/百家好连帽卫衣", "short_zh": "连帽卫衣", "short_en": "hoodie",
           "features_zh": "宽松连帽卫衣", "features_en": "relaxed hoodie", "wearer": "women"}

OLD_TAIL = ("Realistic casual phone snapshot of this exact product. "
            "真人穿着的随手拍，镜子自拍/半身，生活化室内光. "
            "Natural window light, slight imperfections, not a studio render.")
LOOKS = (
    "手机随手拍，自然窗光，轻微噪点，不是棚拍",
    "胶片质感，颗粒感，暖调，轻微漏光",
    "生活抓拍，侧逆光，背景轻微虚化，抓拍感强",
    "干净浅色背景，柔光，色调偏冷，杂志感构图",
    "午后斜光，真实阴影，轻微手抖，非精修",
    "室内暖黄灯，居家感，前景有遮挡物，真实生活角落",
)

lines = []
for slot in (0, 1):
    plan = scene_planner.plan(PROFILE, 4, style="model", seed=f"demo|{slot}", offset=slot * 4)
    lines.append(f"\n########## 商品{slot + 1}（offset={slot * 4}）##########")
    for index, scene in enumerate(plan["scenes"], 1):
        look_index = (hash(str(slot)) % 7 + (index - 1)) % len(LOOKS)
        old = scene["en"].split("\n\n")[0] + "\n\n" + OLD_TAIL
        new = (scene["en"].split("\n\n")[0] + "\n\nRealistic casual snapshot of this exact product. "
               "真人穿着，镜子自拍/半身为主，生活化光." + f" Look: {LOOKS[look_index]}."
               + " Not a studio render, no text overlay, no watermark.")
        lines.append(f"\n--- 第 {index} 篇 ---")
        lines.append("改前（旧代码，地点/动作/机位都从第 1 套开始，尾巴固定）：\n" + old)
        lines.append("\n改后（当前代码，全批轮转 + 每篇换拍法）：\n" + new)

out = ROOT / "data" / "_prompt_compare.txt"
out.write_text("\n".join(lines), encoding="utf-8")
print("wrote", out)
