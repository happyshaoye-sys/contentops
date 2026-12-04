"""把 rpa_agent.js 里的 `await ensureListPage();` 换成带错误返回的守卫（一次性脚本）。"""

import io

PATH = r"product-page-extension/rpa_agent.js"
OLD = "  await ensureListPage();\n"
NEW = (
    "  if (!(await ensureListPage())) {\n"
    "    return {state: \"failed\", error_type: \"wrong_page\",\n"
    "      message: \"当前不在商机发现列表页（可能停在商机详情页），请让扩展重新打开列表页再执行。\"};\n"
    "  }\n"
)

with io.open(PATH, encoding="utf-8") as handle:
    text = handle.read()

count = text.count(OLD)
text = text.replace(OLD, NEW)
with io.open(PATH, "w", encoding="utf-8", newline="") as handle:
    handle.write(text)
print("replaced", count)
