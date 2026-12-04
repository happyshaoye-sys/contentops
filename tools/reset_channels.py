"""重置发布通道的熔断/冷却状态（失败几次后通道会进冷却，测试时经常需要清掉）。

用法：
  python tools/reset_channels.py                 # 看各通道状态
  python tools/reset_channels.py rpa --shop basichouse_jituan
  python tools/reset_channels.py all
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row


def overview():
    for row in connection.execute(
            "SELECT shop_id, channel, state, reason, cooldown_until FROM channel_states"
            " ORDER BY shop_id, channel"):
        flag = "CLOSED" if row["state"] != "OPEN" else row["state"]
        print(f"  {row['shop_id']:<18} {row['channel']:<14} {flag:<8}"
              f" 冷却至 {row['cooldown_until'] or '—'} | {str(row['reason'])[:40]}")


args = sys.argv[1:]
if not args:
    overview()
    sys.exit(0)
channel = args[0]
shop = "basichouse_jituan"
if "--shop" in args:
    shop = args[args.index("--shop") + 1]
if channel == "all":
    connection.execute(
        "UPDATE channel_states SET state='CLOSED', reason='人工重置', cooldown_until=NULL,"
        " half_open_test_task=NULL WHERE shop_id=?", (shop,))
else:
    connection.execute(
        "UPDATE channel_states SET state='CLOSED', reason='人工重置', cooldown_until=NULL,"
        " half_open_test_task=NULL WHERE shop_id=? AND channel=?", (shop, channel))
connection.commit()
print(f"已重置 {shop} 的 {'全部通道' if channel == 'all' else channel}：")
overview()
