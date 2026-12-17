# -*- coding: utf-8 -*-
"""一次性维护：隔离损坏文件 + 全仓编码体检 + 结果汇总。

把之前散落在对话里的多条 PowerShell 合并成一条命令：
    python tools/maintenance.py            # 只体检 + 预览要移动的文件（不动手）
    python tools/maintenance.py --apply    # 真的把损坏文件挪进 _corrupt 目录

做三件事：
    1. 扫描全仓：非 UTF-8 / 含 U+FFFD 的文件
    2. 把已知的损坏文件移进 docs/_corrupt、contentops/_corrupt（不删除，可随时找回）
    3. 打印一份汇总，方便贴回对话

安全设计：
    - 默认 dry-run，什么都不改
    - 只移动、不删除
    - `const.quotes1.bak` 单独标注——它是**完好但过期**的文件（3.39.1），
      最容易被人误当备份恢复，所以也要挪走。
"""
from __future__ import annotations

import argparse
import io
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[1]
BAD = "\ufffd"
SKIP_DIRS = {".git", "node_modules", "__pycache__", "data", "release", ".venv",
             "sucai-filler-v5.4.238", "_corrupt"}
SUFFIXES = {".py", ".md", ".txt", ".json", ".yaml", ".yml", ".js", ".css", ".html",
            ".cmd", ".bat", ".csv"}

# 已知损坏/危险文件：(相对路径, 隔离目标目录, 说明)
QUARANTINE = [
    ("docs/买家秀.md", "docs/_corrupt", "损坏（1,271 处 �），仅作存档"),
    ("docs/买家秀.md.bak", "docs/_corrupt", "GBK 乱码，551 行"),
    ("docs/买家秀.md.damaged", "docs/_corrupt", "与 .bak 重复"),
    ("contentops/const.corrupt.bak", "contentops/_corrupt", "非 UTF-8"),
    ("contentops/const.before_patch.bak", "contentops/_corrupt", "非 UTF-8"),
    ("contentops/const.quotes1.bak", "contentops/_corrupt",
     "完好但过期(3.39.1)——最危险，别拿它覆盖 const.py"),
    # 上次恢复尝试留下的临时产物（转储 / 日志），只移动不删除
    ("tools/_recover_log.txt", "tools/_corrupt", "上次恢复日志，非 UTF-8"),
    ("tools/_const_corrupt.txt", "tools/_corrupt", "损坏 const.py 的转储，414 处损坏字符"),
    ("tools/_const_left.txt", "tools/_corrupt", "排查残留，249 处损坏字符"),
    ("tools/_const_lines.txt", "tools/_corrupt", "排查残留，96 处损坏字符"),
]

# 这些文件**刻意**包含 `�`——它们就是用来描述/检测这个问题的，
# 计进「损坏」会造成永远修不完的假阳性（2026-12-06 实测：10 个报警里 7 个是这种）。
INTENTIONAL = {
    "tools/scan_encoding.py",
    "tools/maintenance.py",
    "tools/fix_doc_mojibake.py",
    "docs/买家秀-2026-12-06-重写.md",
    "docs/交接-2026-12-02-买家秀与搜推.md",
    "docs/交接-2026-12-03-搜推本地上传.md",
    "docs/交接-2026-12-03-项目总览.md",
}


def scan() -> tuple[list[Path], list[tuple[Path, int]], list[tuple[Path, int]]]:
    """返回 (无法解码的文件, [(含损坏字符的文件, 处数)], [(刻意提及的文件, 处数)])"""
    broken, lossy, intentional = [], [], []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in SUFFIXES:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            broken.append(path)
            continue
        except OSError:
            continue
        count = text.count(BAD)
        if not count:
            continue
        relative = path.relative_to(ROOT).as_posix()
        (intentional if relative in INTENTIONAL else lossy).append((path, count))
    return broken, lossy, intentional


def main() -> int:
    parser = argparse.ArgumentParser(description="一次性维护：隔离坏文件 + 编码体检")
    parser.add_argument("--apply", action="store_true", help="真的移动文件（默认只预览）")
    args = parser.parse_args()

    print("== 一、待隔离的已知损坏文件")
    moved = 0
    for relative, target_dir, note in QUARANTINE:
        source = ROOT / relative
        if not source.is_file():
            print(f"   [跳过] {relative}（不存在，可能已处理）")
            continue
        target = ROOT / target_dir / source.name
        print(f"   [{'移动' if args.apply else '待移动'}] {relative} → {target_dir}/")
        print(f"            {note}")
        if args.apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(source), str(target))
                moved += 1
            except OSError as error:
                print(f"            移动失败：{error}")

    print("\n== 二、全仓编码体检")
    broken, lossy, intentional = scan()
    print(f"   无法按 UTF-8 解码：{len(broken)} 个")
    for path in broken:
        print(f"      {path.relative_to(ROOT)}")
    print(f"   能解码但含 `�`：{len(lossy)} 个")
    for path, count in sorted(lossy, key=lambda item: -item[1]):
        print(f"      {count:>6} 处  {path.relative_to(ROOT)}")
    if intentional:
        print(f"   刻意提及 `�`（工具/文档在描述这个问题，不算损坏）：{len(intentional)} 个")

    print("\n== 汇总")
    print(f"   已隔离 {moved} 个（--apply 时生效）｜仍有问题的文件 {len(broken) + len(lossy)} 个")
    if not args.apply:
        print("   这是预览。确认无误后加 --apply 真移动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
