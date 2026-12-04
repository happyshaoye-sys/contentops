"""修买家秀视图里的 CSS 类：用项目已有的 .field-row / 去掉未定义的 .input。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

path = pathlib.Path("web/js/views/buyershow.js")
text = path.read_text(encoding="utf-8")
before = text

text = text.replace('class="form-row"', 'class="field-row"')
text = text.replace('class="input" ', '')
text = text.replace('<div class="field-row">\n          <label class="field"><span>套数',
                    '<div class="field-row three">\n          <label class="field"><span>套数')

path.write_text(text, encoding="utf-8")
print("changed:", before != text)
for needle in ('form-row', 'class="input"'):
    print(f"  剩余 {needle}: {text.count(needle)}")
print("field-row:", text.count("field-row"))
