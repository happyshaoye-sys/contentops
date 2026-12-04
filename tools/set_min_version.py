"""临时把扩展版本门槛降到指定版本（方便用已在线的版本做联调）。用法：python tools/set_min_version.py 2.24.0"""

import io
import re
import sys

version = sys.argv[1] if len(sys.argv) > 1 else "2.24.0"
path = "contentops/const.py"
with io.open(path, encoding="utf-8") as handle:
    text = handle.read()
text, count = re.subn(r'EXTENSION_MIN_VERSION = "[^"]*"', f'EXTENSION_MIN_VERSION = "{version}"', text)
with io.open(path, "w", encoding="utf-8", newline="") as handle:
    handle.write(text)
print(f"EXTENSION_MIN_VERSION -> {version}（替换 {count} 处）")
