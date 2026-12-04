"""修复被 PowerShell 5.1 写坏的 manifest.json（description / default_title 里各少了引号）。"""

import json
import pathlib

PATH = pathlib.Path("product-page-extension/manifest.json")
raw = PATH.read_bytes()
text = raw.decode("utf-8", "replace")

text = text.replace(
    '"description": "内容运营中台\ufffd?RPA 执行端：采集商品素材回传中台、领取并执行发布任务、'
    '批量提报商机与新品报名、回传平台回执\ufffd?,',
    '"description": "内容运营中台的 RPA 执行端：采集商品素材回传中台、领取并执行发布任务、'
    '批量提报商机与新品报名、回传平台回执。",',
)
text = text.replace('"default_title": "内容运营中台 · 执行\ufffd?,', '"default_title": "内容运营中台 · 执行端",')

if "\ufffd" in text:
    raise SystemExit("还有坏字节没修：\n" + "\n".join(
        line for line in text.split("\n") if "\ufffd" in line))

data = json.loads(text)
print("version:", data["version"])
print("name:", data["name"])
print("description:", data["description"])
print("action:", data["action"])
PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("rewritten ok")
