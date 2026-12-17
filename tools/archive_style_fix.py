# -*- coding: utf-8 -*-
"""把共享盘上「只有商品 ID、缺款号」的归档目录改回 `<款号>-<商品ID>`。

背景（2026-12-06 运营发现）：
    AI买家秀\\12月\\1206\\ 下出现了 `1100641886875`、`1101595318882` 这种纯商品 ID 目录。
    根因是 archive.target_dir 在款号取不到时静默退化成纯商品 ID：
        款号来自 style_mappings（先按店铺、再回退 local），没有记录就为空。
    现在已经补了告警（archive._warn_missing_style），但**盘上已经建错的目录还得改名**。

用法：
    # 只看不改（默认，安全）
    python tools/archive_style_fix.py

    # 指定根目录（可给多个，逗号分隔）
    python tools/archive_style_fix.py --root "\\\\10.1.22.253\\...\\Ai\\AI买家秀"

    # 两个根一起看（AI买家秀 + 内容素材）
    python tools/archive_style_fix.py --all

    # 确认没问题再真改名
    python tools/archive_style_fix.py --apply

流程：先补款号（素材中心 / 扩展 style_code_fetch）→ 再跑这个改名。
没款号的会列在最后「待补款号」里，那些改不了。
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import archive, db  # noqa: E402

DIGITS_MIN, DIGITS_MAX = 6, 20       # 商品 ID 长度范围（与 image_lab.parse_product_ids 一致）


def style_lookup(connection, product_id: str, shop_id: str = "") -> tuple[str, str]:
    """返回 (款号, 来源店铺)。先按给定店铺，再扫全表。"""
    if shop_id:
        row = connection.execute(
            "SELECT style_code FROM style_mappings WHERE shop_id=? AND product_id=?",
            (shop_id, product_id)).fetchone()
        if row and str(row["style_code"] or "").strip():
            return str(row["style_code"]).strip(), shop_id
    row = connection.execute(
        "SELECT shop_id, style_code FROM style_mappings WHERE product_id=?"
        " AND TRIM(COALESCE(style_code,''))<>'' LIMIT 1", (product_id,)).fetchone()
    if row:
        return str(row["style_code"]).strip(), str(row["shop_id"])
    return "", ""


def iter_bare_dirs(root: Path):
    """找出名字是纯数字的目录（= 缺款号的归档目录）。"""
    if not root.is_dir():
        return
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            name = child.name
            if name.isdigit() and DIGITS_MIN <= len(name) <= DIGITS_MAX:
                yield child
            else:
                stack.append(child)


def count_files(folder: Path) -> int:
    try:
        return sum(1 for child in folder.iterdir() if child.is_file())
    except OSError:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="归档目录补款号/改名（默认只预览）")
    parser.add_argument("--root", default="", help="归档根目录，逗号分隔多个")
    parser.add_argument("--all", action="store_true", help="同时处理 AI买家秀 与 内容素材 两个根")
    parser.add_argument("--shop", default="", help="优先按该店铺查款号")
    parser.add_argument("--apply", action="store_true", help="真的改名（默认只打印）")
    args = parser.parse_args()

    with db.connect() as connection:
        roots: list[str] = []
        if args.root:
            roots = [item.strip() for item in args.root.split(",") if item.strip()]
        if args.all or not roots:
            roots.append(archive.lab_archive_root(connection))
        if args.all:
            roots.append(archive.archive_root(connection))

        planned, missing, renamed, conflicts = [], [], [], []
        for root_text in dict.fromkeys(roots):
            root = Path(root_text)
            print(f"== {root}")
            if not root.is_dir():
                print("   （目录不存在或共享盘没连上）")
                continue
            for folder in iter_bare_dirs(root):
                product_id = folder.name
                style_code, shop = style_lookup(connection, product_id, args.shop)
                files = count_files(folder)
                if not style_code:
                    missing.append((product_id, str(folder), files))
                    print(f"   [缺款号] {product_id}  {files} 张  {folder}")
                    continue
                target = folder.with_name(f"{style_code}-{product_id}")
                planned.append((folder, target, files, shop))
                if target.exists():
                    conflicts.append((folder, target))
                    print(f"   [冲突] {product_id} → {target.name} 已存在，跳过")
                    continue
                print(f"   [{ '改' if args.apply else '待改' }] {product_id} → {target.name}"
                      f"  ({files} 张，款号来自 {shop})")
                if args.apply:
                    try:
                        folder.rename(target)
                        renamed.append(target)
                    except OSError as error:
                        print(f"         改名失败：{error}")

        print()
        print(f"根目录 {len(roots)} 个｜待改 {len(planned)}｜已改 {len(renamed)}"
              f"｜冲突 {len(conflicts)}｜缺款号 {len(missing)}")
        if missing:
            print("\n待补款号（先去素材中心补，补完再跑一次 --apply）：")
            for product_id, _folder, files in missing:
                print(f"   {product_id}  {files} 张")
        if not args.apply and planned:
            print("\n以上只是预览。确认无误后加 --apply 真改名。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
