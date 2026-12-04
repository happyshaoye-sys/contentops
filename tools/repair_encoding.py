import sys
from pathlib import Path

path = Path(r"E:\06-运营\小插件\内容管理看板\web\js\views\readiness.js")
raw = path.read_bytes()
print("bytes:", len(raw), "first bytes:", raw[:8])

for codec in ("utf-8", "gbk", "utf-8-sig"):
    try:
        text = raw.decode(codec)
        print(f"{codec} ok, sample:", text[180:250].replace("\n", " "))
    except Exception as error:
        print(codec, "fail", error)

# 关键：看是否能用 gbk 编码后按 utf-8 解码
text = raw.decode("utf-8", errors="replace")
for target in ("gbk", "gb18030", "latin-1"):
    try:
        fixed = text.encode(target, errors="strict").decode("utf-8", errors="strict")
        if "准入" in fixed or "检查" in fixed:
            path.write_text(fixed, encoding="utf-8")
            print("repaired via", target, len(fixed))
            break
    except Exception as error:
        print(target, "fail", type(error).__name__)
else:
    print("no reversible route")
