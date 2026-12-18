"""把 scene_planner 现在所有场景轴词表导出成 docs/场景轴清单-2026-12-18.md。只读（只写这一个 md）。"""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner as sp  # noqa: E402

TABLES = ("LOCATIONS_MODEL", "LOCATIONS_PRODUCT", "LOCATION_MODIFIERS", "ACTIONS_MODEL",
          "ACTIONS_PRODUCT", "CAMERAS", "LIGHTS", "PERSONS", "PERSONS_EXTRA", "PROPS",
          "DETAIL_CLAUSES", "SEASON_LIGHTS", "SEASON_MARKS", "MIRROR_CAMERAS", "MIRROR_PLACE_WORDS",
          "VEHICLE_WORDS", "FIXTURE_LIGHT_WORDS", "RACK_ACTION_WORDS", "RACK_PLACE_WORDS",
          "HEAVY_OUTERWEAR_TITLE", "HEAVY_OUTERWEAR_BANNED_LOCATIONS",
          "MIRROR_ACTIONS", "OUTDOOR_ACTION_WORDS", "INDOOR_ACTION_WORDS", "PLACE_NEUTRAL_ACTIONS")
TITLES = {
    "LOCATIONS_MODEL": "地点轴（模特款）",
    "LOCATIONS_PRODUCT": "地点轴（静物款）",
    "LOCATION_MODIFIERS": "地点修饰（时段/天气，接在地点后面）",
    "ACTIONS_MODEL": "动作轴（模特款）",
    "ACTIONS_PRODUCT": "动作轴（静物款）",
    "CAMERAS": "机位轴",
    "LIGHTS": "光线轴",
    "PERSONS": "人物轴（体型/发型/气质）",
    "PERSONS_EXTRA": "人物轴·扩充",
    "PROPS": "道具（静物款「旁边放着…」）",
    "DETAIL_CLAUSES": "细节落点（机位拍什么）",
    "SEASON_LIGHTS": "季节光线（按季节，排在光线池前面）",
    "SEASON_MARKS": "季节生活痕迹（模特款才拼进场景句）",
    "MIRROR_CAMERAS": "必须是镜面自拍的机位",
    "MIRROR_PLACE_WORDS": "有镜子的地点关键词",
    "VEHICLE_WORDS": "交通工具关键词（不配家具灯）",
    "FIXTURE_LIGHT_WORDS": "家具灯关键词（车里不配）",
    "RACK_ACTION_WORDS": "衣架类动作关键词",
    "RACK_PLACE_WORDS": "有衣架/衣柜的地点关键词",
    "HEAVY_OUTERWEAR_TITLE": "厚外套商品关键词",
    "HEAVY_OUTERWEAR_BANNED_LOCATIONS": "厚外套不排的地点",
    "MIRROR_ACTIONS": "必须是镜子的动作",
    "OUTDOOR_ACTION_WORDS": "户外动作关键词",
    "INDOOR_ACTION_WORDS": "室内动作关键词",
    "PLACE_NEUTRAL_ACTIONS": "不分室内外的动作",
}

lines = ["# 场景轴清单（2026-12-18，以 `contentops/scene_planner.py` 为准）", "",
         "> 场景句的组成：**地点 + 地点修饰** → **光线** → **人物（体型/发型/气质）** → **动作** → "
         "**当季生活痕迹（模特款）** → **机位 + 细节落点**。", ""]
for name in TABLES:
    value = getattr(sp, name, None)
    title = TITLES.get(name, name)
    if value is None:
        lines.append(f"## {title} (`{name}`)：代码里没有这个表")
        lines.append("")
        continue
    if isinstance(value, dict):
        lines.append(f"## {title} (`{name}`) · {len(value)} 个季节")
        lines.append("")
        for key, rows in value.items():
            lines.append(f"- **{key}**（{len(rows)} 条）")
            for row in rows:
                cells = row if isinstance(row, (tuple, list)) else (row,)
                lines.append("  - " + " ｜ ".join(str(c) for c in cells))
        lines.append("")
        continue
    rows = list(value)
    lines.append(f"## {title} (`{name}`) · {len(rows)} 条")
    lines.append("")
    for index, row in enumerate(rows, 1):
        cells = row if isinstance(row, (tuple, list)) else (row,)
        lines.append(f"{index}. " + " ｜ ".join(str(c) for c in cells))
    lines.append("")

lines += [
    "## 配对规则（哪些轴不能随便组）",
    "",
    "| 规则 | 内容 |",
    "| --- | --- |",
    f"| 镜面自拍 | 机位是 `{'/'.join(sp.MIRROR_CAMERAS)}` 时，地点必须含 `{'/'.join(sp.MIRROR_PLACE_WORDS)}` |",
    f"| 镜面动作 | 动作含 `{'/'.join(sp.MIRROR_ACTIONS)}` 时，地点必须含 镜/卫生间/衣柜/试衣间 |",
    f"| 衣架动作 | 动作含 `{'/'.join(sp.RACK_ACTION_WORDS)}` 时，地点必须含 `{'/'.join(sp.RACK_PLACE_WORDS)}` |",
    f"| 车内光线 | 地点含 `{'/'.join(sp.VEHICLE_WORDS)}` 时，光线不能含 `{'/'.join(sp.FIXTURE_LIGHT_WORDS)}` |",
    "| 室内/户外 | 光线与地点的室内外必须一致；户外动作只能配户外地点，室内动作只能配室内地点 |",
    "| 季节痕迹 | 模特款才加；`_mark_for` 按室内/室外挑；商品不是外套时不许出现「厚外套+羊毛围巾」；"
    "厚外套（羽绒/大衣…）也不再叠一件外套 |",
    f"| 厚外套地点 | 厚外套不排：{'、'.join(sp.HEAVY_OUTERWEAR_BANNED_LOCATIONS)} |",
    "| 批次去重 | 整批 (地点, 动作) 组合不重复；同款内动作/光线不重复；同款第 1 篇远景、最后 1 篇近景 |",
    "| 商品短名 | 材质与品类词重叠时去重（针织 + 针织衫 → 针织毛衣 / knit sweater） |",
    "",
]

target = ROOT / "docs" / "场景轴清单-2026-12-18.md"
target.write_text("\n".join(lines), encoding="utf-8")
print(f"已写 {target}（{len(lines)} 行）")
for name in TABLES:
    value = getattr(sp, name, None)
    if isinstance(value, dict):
        total = sum(len(v) for v in value.values())
        print(f"  {name:30} {total} 条 / {len(value)} 组")
    elif value is not None:
        print(f"  {name:30} {len(list(value))} 条")
