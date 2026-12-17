# -*- coding: utf-8 -*-
"""补救 docs/买家秀.md 的编码损坏（`�` 损坏字符）。

背景：
    2026-12-02 一次 PowerShell 事故（Get-Content 按 ANSI 读 + Set-Content 按 UTF-8 写）
    把这份文档搞成乱码；之后做了「机械还原」，但留下了上千个 `�`（丢失的字节）。
    现场有三个文件：
        docs/买家秀.md           893 行，UTF-8 可读，但散布 `�`
        docs/买家秀.md.bak       GBK 乱码（涔板绉€ = 买家秀），551 行
        docs/买家秀.md.damaged   与 .bak 同样乱码

这个工具做两件事：
    1. **反解乱码**：乱码.encode('gbk').decode('utf-8') 拿回疑似原文；
    2. **按行填补**：对当前 .md 里带 `�` 的行，在反解结果里找最相似的一行，
       相似度够高且对方没有 `�` 时才替换。

绝不覆盖原文件，结果写到 docs/买家秀.restored.md，并打印统计。
反解是**有损**的（原文丢掉的字节找不回来），所以一定要人工抽查再采用。

用法：
    python tools/fix_doc_mojibake.py                 # 用默认三份文件
    python tools/fix_doc_mojibake.py --dry           # 只看统计，不写文件
    python tools/fix_doc_mojibake.py --min-ratio 0.75
"""
from __future__ import annotations

import argparse
import difflib
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DOCS = Path(__file__).resolve().parents[1] / "docs"
CURRENT = DOCS / "买家秀.md"
BACKUPS = [DOCS / "买家秀.md.bak", DOCS / "买家秀.md.damaged"]
OUTPUT = DOCS / "买家秀.restored.md"
BAD = "\ufffd"                       # �


def reverse_mojibake(text: str) -> tuple[str, str]:
    """把「UTF-8 被当 GBK 读」的乱码尽量还原。返回 (还原结果, 说明)。"""
    for encoding in ("gbk", "gb18030", "cp936"):
        try:
            raw = text.encode(encoding)
        except UnicodeEncodeError:
            continue
        try:
            return raw.decode("utf-8"), f"{encoding} 严格反解成功"
        except UnicodeDecodeError as error:
            return raw.decode("utf-8", errors="replace"), f"{encoding} 反解部分失败：{str(error)[:80]}"
    return text, "无法按 GBK 反解（可能不是这种乱码）"


def load_lines(path: Path, reverse: bool) -> tuple[list[str], str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return [], f"读不了：{error}"
    note = ""
    if reverse:
        text, note = reverse_mojibake(text)
    return text.splitlines(), note


def bad_count(text: str) -> int:
    return text.count(BAD)


def build_pool(backup_lines: list[str]) -> list[str]:
    """候选行：去掉首尾空白、丢掉空行和本身还带损坏字符的行。"""
    return [line.strip() for line in backup_lines
            if line.strip() and BAD not in line and "?" not in line]


def main() -> int:
    parser = argparse.ArgumentParser(description="补救 买家秀.md 的 `�` 损坏字符")
    parser.add_argument("--current", default=str(CURRENT))
    parser.add_argument("--out", default=str(OUTPUT))
    parser.add_argument("--min-ratio", type=float, default=0.72, help="判定为同一行的相似度下限")
    parser.add_argument("--dry", action="store_true", help="只统计，不写文件")
    args = parser.parse_args()

    current_path = Path(args.current)
    if not current_path.is_file():
        print(f"找不到 {current_path}")
        return 1
    current_text = current_path.read_text(encoding="utf-8", errors="replace")
    current_lines = current_text.splitlines()
    before = bad_count(current_text)
    print(f"当前文件：{current_path.name}｜{len(current_lines)} 行｜损坏字符 {before} 个")

    pool: list[str] = []
    for backup in BACKUPS:
        if not backup.is_file():
            print(f"备份缺失：{backup.name}")
            continue
        lines, note = load_lines(backup, reverse=True)
        good = build_pool(lines)
        pool.extend(good)
        print(f"  {backup.name}：{len(lines)} 行 → 候选 {len(good)} 行｜{note}")
    # 去重保序
    pool = list(dict.fromkeys(pool))
    print(f"候选池合计 {len(pool)} 行")

    if not pool:
        print("\n没有可用候选——备份反解后仍是乱码，只能人工重写正文。")
        return 1

    out_lines, filled, missed = [], 0, []
    for index, line in enumerate(current_lines, 1):
        if BAD not in line:
            out_lines.append(line)
            continue
        probe = line.strip()
        best, ratio = "", 0.0
        for candidate in pool:
            score = difflib.SequenceMatcher(None, probe, candidate).ratio()
            if score > ratio:
                best, ratio = candidate, score
        if best and ratio >= args.min_ratio:
            out_lines.append(best)
            filled += 1
        else:
            out_lines.append(line)
            missed.append(index)

    result = "\n".join(out_lines) + "\n"
    after = bad_count(result)
    print()
    print(f"按行填补：成功 {filled} 行｜仍有损坏 {len(missed)} 行")
    print(f"损坏字符：{before} → {after}")
    if missed:
        print(f"未能修复的行号（前 30）：{missed[:30]}")

    if args.dry:
        print("\n--dry：未写文件。")
        return 0
    Path(args.out).write_text(result, encoding="utf-8")
    print(f"\n已写出：{args.out}")
    print("⚠ 反解是有损的，务必人工抽查后再替换原文件。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
