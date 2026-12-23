"""图文飞轮「导出数据」到底成没成：队列回执 + 落盘表 + 当天快照规模。

用法：
    python tools/flywheel_export_status.py                     # 默认集团店 + 今天
    python tools/flywheel_export_status.py basichouse_jituan 2026-12-23
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, flywheel, flywheel_inputs  # noqa: E402

SHOP = sys.argv[1] if len(sys.argv) > 1 else "basichouse_jituan"
DAY = sys.argv[2] if len(sys.argv) > 2 else flywheel.business_day()


def main():
    print(f"店铺 {SHOP} · 业务日 {DAY}")
    with db.connect() as connection:
        info = flywheel.export_status(connection, SHOP, DAY)
    print(f"\n队列里的最近一次导出：{info['state'] or '从没导出过'}"
          + (f"（{info['at']}）" if info["at"] else ""))
    if info["message"]:
        print(f"回执：{info['message']}")
    print(f"\n落盘 {info['file_count']}/{info['total_files']} 张表：")
    for item in info["files"]:
        print(f"  {item['at']}  {item['bytes']:>9,} 字节  {item['name']}")
    if info["missing"]:
        print(f"  缺：{'、'.join(info['missing'])}")
    snap = info["snapshot"]
    if snap["exists"]:
        print(f"\n当天快照：{snap['rows']:,} 个商品（{snap['tagged']:,} 个带标签）"
              f"，{snap['pulled_at']} 写入")
    else:
        print("\n当天快照：还没有（导出成功后会自动生成）")

    folder = flywheel.export_dir(SHOP, DAY)
    print(f"\n文件目录：{folder}")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 - 命令行工具，直接给 readable 报错
        print(f"查不到：{type(error).__name__}: {error}")
        raise SystemExit(1)
