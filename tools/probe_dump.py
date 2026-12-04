"""打印最近一次发布页取证的内容（写文件，避免控制台编码问题）。"""

import glob
import io
import json

path = sorted(glob.glob(r"data/_shots/content-probe-*.json"))[-1]
with io.open(path, encoding="utf-8") as handle:
    data = json.load(handle)
# 文件里直接存的是 result（state/message/facts），也兼容 {payload, result} 包一层的老格式
result = data.get("result") if isinstance(data.get("result"), dict) else data
facts = result.get("facts") or {}
out = io.StringIO()
out.write(f"文件: {path}\n")
out.write(f"message: {result.get('message')}\n")
out.write(f"url: {facts.get('url')}\ntitle: {facts.get('title')}\n")
out.write(f"editableCount: {facts.get('editableCount')}\n")
out.write(f"inputs: {len(facts.get('inputs') or [])}\n")
for row in (facts.get("inputs") or [])[:12]:
    out.write(f"   {json.dumps(row, ensure_ascii=False)}\n")
out.write(f"fileInputs: {len(facts.get('fileInputs') or [])}\n")
for row in (facts.get("fileInputs") or [])[:5]:
    out.write(f"   {json.dumps(row, ensure_ascii=False)}\n")
out.write(f"buttons: {json.dumps((facts.get('buttons') or [])[:40], ensure_ascii=False)}\n")
out.write(f"radios: {len(facts.get('radios') or [])}\n")
for row in (facts.get("radios") or [])[:10]:
    out.write(f"   {json.dumps(row, ensure_ascii=False)}\n")
out.write(f"sections: {json.dumps(facts.get('sections'), ensure_ascii=False)}\n")
out.write(f"bodySample:\n{str(facts.get('bodySample'))[:1200]}\n")
with io.open(r"data/_shots/probe_readable.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
