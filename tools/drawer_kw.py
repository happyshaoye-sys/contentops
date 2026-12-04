"""看抽屉 HTML 里有没有直达上传的入口。"""

import pathlib
import re

html = pathlib.Path("tools/_drawer.html").read_text(encoding="utf-8")
print("len:", len(html))
for keyword in ("本地上传", "视频上传", "AI视频制作", "上传", "素材库", "选择", 'type="file"', "input"):
    print(f"  {keyword}: {html.count(keyword)}")

print("\n--- 含「上传」的片段 ---")
for match in re.finditer("上传", html):
    start = max(0, match.start() - 120)
    print("...", html[start:match.start() + 80].replace("><", ">\n   <")[-200:])
    print("-" * 60)

print("\n--- 按钮/可点块 ---")
for match in re.finditer(r"<(button|div|span|li)[^>]*class=\"([^\"]*)\"[^>]*>([^<]{0,20})", html):
    tag, cls, text = match.group(1), match.group(2), match.group(3).strip()
    if text and len(text) <= 12:
        print(f"  {tag} [{cls[:40]}] {text}")
