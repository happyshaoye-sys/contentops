"""把本地图片放进 Windows 剪贴板（Gemini 网页只认真实粘贴，伪造 paste 事件会被忽略）。

用 Windows PowerShell 5.1 的 -STA 模式（pwsh 7 没有 -STA 开关），System.Windows.Forms 能用。
"""

import io
import subprocess
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

PS = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "Add-Type -AssemblyName System.Drawing;"
    "$img=[System.Drawing.Image]::FromFile('{path}');"
    "[System.Windows.Forms.Clipboard]::SetImage($img);"
    "$img.Dispose();"
    "Write-Output 'ok'"
)


def set_image(path) -> tuple[bool, str]:
    source = Path(str(path))
    if not source.is_file():
        return False, f"图片不存在：{source}"
    command = PS.format(path=str(source).replace("'", "''"))
    result = subprocess.run(["powershell.exe", "-STA", "-NoProfile", "-Command", command],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60)
    if "ok" in (result.stdout or ""):
        return True, "剪贴板已放入图片"
    return False, ((result.stderr or result.stdout or "").strip()[:200] or "设置剪贴板失败")


def main():
    if len(sys.argv) < 2:
        print("用法：python tools/clipboard_image.py <图片路径>")
        return 1
    ok, message = set_image(sys.argv[1])
    print(("✓ " if ok else "✗ ") + message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
