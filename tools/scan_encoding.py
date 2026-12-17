# -*- coding: utf-8 -*-
"""扫一遍仓库里的文本文件，找出「编码损坏」的：非 UTF-8 或含 `�`。

背景：2026-12-02 一次 PowerShell 重编码事故（Get-Content 按 ANSI 读 + Set-Content 按 UTF-8 写）
把 docs/买家秀.md 和 contentops/const.*.bak 弄坏了。这个工具用来一次性盘清楚还有哪些文件带伤。

判定：
    非 UTF-8     —— 解码直接失败（典型是被当成 GBK 读写过的乱码）
    含 �(U+FFFD)  —— 能解码，但里面有丢失的字节

用法：
    python tools/scan_encoding.py          # 扫全仓（跳过 data/、release/、node_modules、.git）
    python tools/scan_encoding.py docs     # 只扫某个目录
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "node_modules", "__pycache__", "data", "release", ".venv", "sucai-filler-v5.4.238"}
SUFFIXES = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".js", ".css", ".html", ".cmd", ".bat", ".csv"}
BAD = "\ufffd"

# 刻意包含 `�` 的文件：它们是在描述/检测这个问题，不该算损坏
INTENTIONAL = {
    "tools/scan_encoding.py",
    "tools/maintenance.py",
    "tools/fix_doc_mojibake.py",
    "docs/买家秀-2026-12-06-重写.md",
    "docs/交接-2026-12-02-买家秀与搜推.md",
    "docs/交接-2026-12-03-搜推本地上传.md",
    "docs/交接-2026-12-03-项目总览.md",
}


def main() -> int:
    strict = "--strict" in sys.argv
    args = [item for item in sys.argv[1:] if not item.startswith("--")]
    targets = [Path(args[0])] if args else [ROOT]
    broken, lossy, intentional, scanned = [], [], [], 0
    for base in targets:
        files = [base] if base.is_file() else [
            path for path in base.rglob("*")
            if path.is_file() and path.suffix.lower() in SUFFIXES
            and not any(part in SKIP_DIRS for part in path.parts)]
        for path in files:
            scanned += 1
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                broken.append(path)
                continue
            except OSError:
                continue
            count = text.count(BAD)
            if count:
                relative = path.relative_to(ROOT).as_posix()
                (intentional if relative in INTENTIONAL else lossy).append((path, count))

    print(f"扫描 {scanned} 个文本文件\n")
    print(f"== 完全无法按 UTF-8 解码（{len(broken)} 个）")
    for path in broken:
        print(f"   {path.relative_to(ROOT)}")
    print(f"能解码但含损坏字符 �（{len(lossy)} 个）")
    for path, count in sorted(lossy, key=lambda item: -item[1]):
        print(f"   {count:>6} 处  {path.relative_to(ROOT)}")
    if intentional:
        print(f"\n刻意提及 �（工具/文档在描述该问题，不计为损坏）：{len(intentional)} 个")
        for path, count in intentional:
            print(f"   {count:>6} 处  {path.relative_to(ROOT)}")
    if not broken and not lossy:
        print("\n没有发现编码损坏的文件。")
        return 0
    if strict:
        print("\n--strict：发现编码损坏，退出码 1。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
