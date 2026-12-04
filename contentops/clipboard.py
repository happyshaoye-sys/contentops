"""剪贴板操作（供 Gemini 网页通道把图放进系统剪贴板）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

PS = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "Add-Type -AssemblyName System.Drawing;"
    "$img=[System.Drawing.Image]::FromFile('{path}');"
    "[System.Windows.Forms.Clipboard]::SetImage($img);"
    "$img.Dispose();"
    "Write-Output 'ok'"
)


def set_image(path) -> tuple[bool, str]:
    """把图片放进 Windows 剪贴板（必须是 STA 线程，pwsh 7 没有 -STA，所以用 powershell.exe）。"""
    source = Path(str(path))
    if not source.is_file():
        return False, f"图片不存在：{source}"
    command = PS.format(path=str(source).replace("'", "''"))
    try:
        result = subprocess.run(["powershell.exe", "-STA", "-NoProfile", "-Command", command],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=60)
    except Exception as error:  # noqa: BLE001
        return False, str(error)[:160]
    if "ok" in (result.stdout or ""):
        return True, "剪贴板已放入图片"
    return False, ((result.stderr or result.stdout or "").strip()[:200] or "设置剪贴板失败")
