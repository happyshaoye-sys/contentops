"""把 submissions.py 里其它 matched_items 的裸切片替换成 _dump_items（保证 JSON 合法）。"""

import io

PATH = r"contentops/submissions.py"
with io.open(PATH, encoding="utf-8") as handle:
    text = handle.read()

replacements = [
    ("json.dumps(matched, ensure_ascii=False)[:4000], detail, opportunity_id, batch_id, now(), now())",
     "_dump_items(matched), detail, opportunity_id, batch_id, now(), now())"),
    ("(len(matched), json.dumps(matched, ensure_ascii=False)[:4000], note, now(), shop_id, module, key))",
     "(len(matched), _dump_items(matched), note, now(), shop_id, module, key))"),
]
count = 0
for old, new in replacements:
    hits = text.count(old)
    text = text.replace(old, new)
    count += hits
    print(f"替换 {hits} 处: {old[:60]}…")
with io.open(PATH, "w", encoding="utf-8", newline="") as handle:
    handle.write(text)
print("total", count)

with io.open(PATH, encoding="utf-8") as handle:
    text = handle.read()
for line in text.splitlines():
    if "json.dumps(matched" in line:
        print("剩余裸切片:", line.strip())
