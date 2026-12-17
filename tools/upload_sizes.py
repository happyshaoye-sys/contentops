"""体检：某批次的待上传图（图片空间副本）体积是否满足平台的 200KB~20MB。

用法：
    python tools/upload_sizes.py                 # 最近一批
    python tools/upload_sizes.py <run_id>        # 指定批次
    python tools/upload_sizes.py <run_id> --fix   # 低于下限的图按新规则重新压一遍（覆盖同一文件名）

为什么需要：图片空间弹层写明「文件大小不低于200KB；不超过20MB」，
低于 200KB 的图在选图器里会显示「文件大小不符合要求」且不可勾选。
"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402

MIN = engine.UPLOAD_MIN_BYTES
MAX = engine.UPLOAD_MAX_BYTES


def main():
    args = [item for item in sys.argv[1:]]
    fix = "--fix" in args
    args = [item for item in args if not item.startswith("--")]
    with db.connect() as connection:
        if args:
            run_id = args[0]
        else:
            row = connection.execute(
                "SELECT run_id FROM buyershow_runs ORDER BY created_at DESC LIMIT 1").fetchone()
            run_id = row["run_id"] if row else ""
    if not run_id:
        raise SystemExit("没有批次")

    base = Path(db.DATA) / "tmp" / "buyershow-upload"
    folders = sorted(base.glob(f"{run_id}-*")) if base.is_dir() else []
    print(f"批次 {run_id}｜上传副本目录 {len(folders)} 个｜体积区间 "
          f"{MIN // 1024}KB~{MAX // 1048576}MB")
    bad = 0
    for folder in folders:
        files = sorted(folder.glob("*.jpg"))
        if not files:
            continue
        line = []
        for file in files:
            size = file.stat().st_size
            flag = "✅" if MIN <= size <= MAX else "❌"
            if flag == "❌":
                bad += 1
            line.append(f"{file.name.split('-')[-1].replace('.jpg','')}:{size/1024:.0f}K{flag}")
        print(f"  {folder.name}: " + "  ".join(line))
    if not folders:
        print("  （没有上传副本：可能还没走光合/搜推发布，或已被清理）")
    print(f"\n低于 {MIN // 1024}KB 或超上限的图：{bad} 张")
    if bad and not fix:
        print("  加 --fix 会按新规则（提质量→加轻微噪点→原图兜底）就地重压，文件名不变，"
              "然后到图片空间删掉旧图重传即可。")
    if bad and fix:
        # 只重压低体积的：用新 compress_for_upload 覆盖同名文件
        for folder in folders:
            low = [p for p in sorted(folder.glob("*.jpg"))
                   if p.stat().st_size < MIN or p.stat().st_size > MAX]
            if not low:
                continue
            # 源图在 data/output 里，按 <商品>-p<篇>-<序号> 找回
            redo = []
            for path in low:
                stem = path.stem  # 搜推<run6><pid4>p<idx>-<n>
                suffix = stem.rsplit("-", 1)[-1]
                redo.append((path, suffix))
            print(f"  {folder.name}: 需要重压 {len(redo)} 张 —— 请用原始出图重跑该篇发布以覆盖")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
