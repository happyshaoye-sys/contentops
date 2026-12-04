"""把 .cmd 启动脚本规整成「纯 ASCII + CRLF」——cmd.exe 读 .cmd 时按 GBK 解码、且必须有 CRLF，
否则会出现 `'uncher.cmd' is not recognized` 这种行被拆断的怪错误（2026-12-04 实踩）。

用法：python tools/fix_cmd_lineendings.py [--check]
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ["launcher.cmd", "启动中台.cmd", "启动浏览器.cmd"]
CHECK_ONLY = "--check" in sys.argv

problems = []
for name in TARGETS:
    path = ROOT / name
    if not path.is_file():
        continue
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gbk", "replace")
    non_ascii = [ch for ch in text if ord(ch) > 127 or ch == "\ufffd"]
    has_crlf = b"\r\n" in raw
    lf_only = raw.count(b"\n") != raw.count(b"\r\n")
    print(f"{name}: 非ASCII {len(non_ascii)} 处｜CRLF={has_crlf}｜纯LF行={lf_only}")
    if non_ascii:
        problems.append(f"{name} 含非 ASCII 字符（{''.join(non_ascii[:20])}）")
    if lf_only:
        problems.append(f"{name} 用了 LF 换行，cmd.exe 会解析错")
    if CHECK_ONLY:
        continue
    if non_ascii or lf_only:
        ascii_text = "".join(ch if ord(ch) < 128 else "?" for ch in text)
        ascii_text = ascii_text.replace("\r\n", "\n").replace("\r", "\n")
        path.write_bytes(ascii_text.replace("\n", "\r\n").encode("ascii"))
        print(f"  → 已修复（ASCII + CRLF）")

if CHECK_ONLY and problems:
    print("\n有问题：")
    for item in problems:
        print("  -", item)
    sys.exit(1)
elif CHECK_ONLY:
    print("\n全部合规")
