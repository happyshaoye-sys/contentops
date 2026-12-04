import pathlib
import re

lines = pathlib.Path("contentops/const.py").read_text(encoding="utf-8").split("\n")
print("lines", len(lines))
longs = [(i + 1, line) for i, line in enumerate(lines) if len(line) > 110]
print("over-long:", len(longs))
for index, line in longs[:12]:
    print(index, len(line), line[:130])
suspicious = [(i + 1, line) for i, line in enumerate(lines)
              if re.search(r'#.*\b[A-Z_]{3,}\s*=\s*[("\[]', line)]
print("suspicious merged:", len(suspicious))
for index, line in suspicious[:12]:
    print(index, line[:150])
