"""打印场景规划器改前/改后的清单（池子条目 + 分布）。"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner as sp  # noqa: E402

lines = []
lines.append("== 池子条目（改后）==")
for name in ("LOCATIONS_MODEL", "LOCATIONS_PRODUCT", "ACTIONS_MODEL", "ACTIONS_PRODUCT",
             "CAMERAS", "LIGHTS", "LOCATION_MODIFIERS", "PROPS"):
    pool = getattr(sp, name)
    lines.append(f"\n{name}（{len(pool)} 条）")
    for zh, en in pool:
        lines.append(f"  {zh} | {en}")
persons = tuple(sp.PERSONS) + tuple(sp.PERSONS_EXTRA)
lines.append(f"\nPERSONS（{len(persons)} 条）")
for row in persons:
    lines.append("  " + "、".join(row[:3]) + " | " + ", ".join(row[3:]))

out = ROOT / "data" / "_pools.txt"
out.write_text("\n".join(lines), encoding="utf-8")
print("wrote", out)
