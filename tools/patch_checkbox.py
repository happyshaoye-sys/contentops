"""把 rpa_agent.js 的勾选框锚点从「仅 input[type=checkbox]」扩到通用选择器（一次性补丁）。"""

import io

PATH = r"product-page-extension/rpa_agent.js"

with io.open(PATH, encoding="utf-8") as handle:
    text = handle.read()

HELPERS = '''// 淘宝的 tbd 组件常用自定义勾选框（role="checkbox" 或带 checkbox 类名的 div），
// 只认 input[type=checkbox] 会一行都读不到——这是之前「读到 0 条商品」的直接原因。
const CHECKBOX_SELECTOR = 'input[type="checkbox"], [role="checkbox"], [class*="checkbox"], [class*="Checkbox"]';

/** 判断勾选框是否选中（兼容 input 与自定义组件）。 */
function isChecked(node) {
  if (!node) return false;
  if (node.tagName === "INPUT") return Boolean(node.checked);
  const aria = node.getAttribute("aria-checked");
  if (aria) return aria === "true";
  return /checked|Checked|is-checked|selected/.test(String(node.className || ""));
}

/** 勾选 / 取消勾选（兼容 input 与自定义组件）。 */
function toggleBox(node) {
  if (node.tagName === "INPUT") {
    node.click();
    return;
  }
  realClick(node);
}

/** 从一行文本里抠出商品标题：去掉「首次上架时间 / 报名方式 / 报名状态」等列。 */'''

OLD_HEADER = "/** 从一行文本里抠出商品标题：去掉「首次上架时间 / 报名方式 / 报名状态」等列。 */"
assert text.count(OLD_HEADER) == 1, text.count(OLD_HEADER)
text = text.replace(OLD_HEADER, HELPERS)

OLD_BOXES = 'const boxes = Array.from(drawer.querySelectorAll(\'input[type="checkbox"]\')).filter(visible);'
assert text.count(OLD_BOXES) == 1, text.count(OLD_BOXES)
text = text.replace(
    OLD_BOXES,
    "const boxes = Array.from(drawer.querySelectorAll(CHECKBOX_SELECTOR)).filter(visible);")

# 行内 checked 判定改用 isChecked
OLD_CHECKED = "      checked: Boolean(box.checked),"
assert text.count(OLD_CHECKED) >= 1, text.count(OLD_CHECKED)
text = text.replace(OLD_CHECKED, "      checked: isChecked(box),")

# 统计复选框数量 / 找复选框作用域也换成通用选择器
OLD_COUNT = 'total += scope.querySelectorAll(\'input[type="checkbox"]\').length;'
assert text.count(OLD_COUNT) == 1
text = text.replace(OLD_COUNT, "total += scope.querySelectorAll(CHECKBOX_SELECTOR).length;")

OLD_SCOPE = 'if (scope.querySelectorAll(\'input[type="checkbox"]\').length) {'
assert text.count(OLD_SCOPE) == 1
text = text.replace(OLD_SCOPE, "if (scope.querySelectorAll(CHECKBOX_SELECTOR).length) {")

OLD_PANEL_ROWS = 'const hasRows = node.querySelectorAll(\'input[type="checkbox"]\').length > 0;'
assert text.count(OLD_PANEL_ROWS) == 1
text = text.replace(OLD_PANEL_ROWS, "const hasRows = node.querySelectorAll(CHECKBOX_SELECTOR).length > 0;")

# discover / submit 里的勾选与已选数量
text = text.replace("const rows = eligibleRows(scope);\n  const items = rows.map((row) => ({id: row.productId, title: row.title, disabled: row.disabled}));",
                    "const rows = eligibleRows(scope);\n  const items = rows.map((row) => ({id: row.productId, title: row.title, disabled: row.disabled}));")
text = text.replace("checked: rows.filter((row) => row.box.checked).length,", "checked: rows.filter((row) => row.checked).length,")
text = text.replace("selected: selectedRaw || String(rows.filter((row) => row.box.checked).length),",
                    "selected: selectedRaw || String(rows.filter((row) => row.checked).length),")

# 提报里「取消多余勾选」和「勾选目标」改用 toggleBox
OLD_UNCHECK = """  let unchecked = 0;
  for (const row of all) {
    if (targets.includes(row) || !row.box.checked) continue;
    row.box.click();
    unchecked += 1;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }"""
assert text.count(OLD_UNCHECK) == 1
text = text.replace(OLD_UNCHECK, """  let unchecked = 0;
  for (const row of all) {
    if (targets.includes(row) || !row.checked) continue;
    toggleBox(row.box);
    unchecked += 1;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }""")

OLD_CHECK = """  let checked = 0;
  for (const row of targets) {
    if (!row.box.checked) row.box.click();
    await new Promise((resolve) => setTimeout(resolve, 120));
    if (row.box.checked) checked += 1;
  }"""
assert text.count(OLD_CHECK) == 1
text = text.replace(OLD_CHECK, """  let checked = 0;
  for (const row of targets) {
    if (!row.checked) toggleBox(row.box);
    await new Promise((resolve) => setTimeout(resolve, 120));
    if (isChecked(row.box)) checked += 1;
  }""")

with io.open(PATH, "w", encoding="utf-8", newline="") as handle:
    handle.write(text)
print("patched")
