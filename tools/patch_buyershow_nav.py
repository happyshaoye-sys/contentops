"""把买家秀视图挂进前端导航（web/js/app.js）+ 补图墙样式。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


patch("web/js/app.js", [
    ('import * as outputs from "./views/outputs.js";',
     'import * as outputs from "./views/outputs.js";\nimport * as buyershow from "./views/buyershow.js";',
     "import"),
    ('  { group: "资源", code: "publish", label: "发布中心", icon: "↗", view: publish, subtitle: "频控校验 · RPA/协议双通道 · 回执回查" },',
     '  { group: "资源", code: "publish", label: "发布中心", icon: "↗", view: publish, subtitle: "频控校验 · RPA/协议双通道 · 回执回查" },\n'
     '  { group: "资源", code: "buyershow", label: "买家秀", icon: "❁", view: buyershow, subtitle: "AI 出图 4 张套图 + 文案 · 人工审核后发布" },',
     "导航项"),
])

style = pathlib.Path("web/css/style.css")
text = style.read_text(encoding="utf-8")
if ".bs-wall" not in text:
    text += """
/* 买家秀图墙 */
.bs-wall { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; }
.bs-item { margin: 0; border: 1px solid var(--line, #e5e7eb); border-radius: 10px; overflow: hidden;
  background: var(--panel, #fff); }
.bs-item img { display: block; width: 100%; aspect-ratio: 3 / 4; object-fit: cover; cursor: zoom-in; }
.bs-item figcaption { padding: 6px 8px; font-size: 12px; color: #6b7280; }
"""
    style.write_text(text, encoding="utf-8")
    print("  ✓ web/css/style.css 图墙样式")
print("done")
