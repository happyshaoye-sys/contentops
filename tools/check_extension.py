"""按 ES module 校验扩展后台脚本（manifest 是 "type": "module"，node --check 默认按 CJS 解析会漏）。

用法：python tools/check_extension.py
"""

import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

FILE = Path("product-page-extension/background.js")


def main():
    if not FILE.is_file():
        print("找不到 background.js")
        return 1
    temp = Path(tempfile.gettempdir()) / "dsh-bg-check.mjs"
    shutil.copyfile(FILE, temp)
    result = subprocess.run(["node", "--check", str(temp)], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode == 0:
        print("✓ module 模式语法通过")
        return 0
    print("✗ module 模式语法错误（Chrome 会因此拒绝启动 service worker）：")
    print((result.stderr or "").strip()[:1200])
    return 1


if __name__ == "__main__":
    sys.exit(main())
