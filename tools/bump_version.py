"""同时升扩展版本（manifest.json）与中台要求的最低版本（const.py），一律按 UTF-8 读写。

用法：python tools/bump_version.py 3.39.2
"""

import json
import pathlib
import re
import sys

MANIFEST = pathlib.Path("product-page-extension/manifest.json")
CONST = pathlib.Path("contentops/const.py")


def main():
    if len(sys.argv) < 2:
        raise SystemExit("用法：python tools/bump_version.py 3.39.2")
    version = sys.argv[1].strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"版本号不合法：{version}")

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    manifest["version"] = version
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    text = CONST.read_text(encoding="utf-8")
    text, count = re.subn(r'EXTENSION_MIN_VERSION = "[^"]*"', f'EXTENSION_MIN_VERSION = "{version}"', text)
    CONST.write_text(text, encoding="utf-8")
    print(f"manifest + const 升到 {version}（const 替换 {count} 处）")


if __name__ == "__main__":
    main()
