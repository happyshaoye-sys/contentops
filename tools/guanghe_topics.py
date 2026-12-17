"""光合发布「话题活动」的查看与切换（轻量版：不改扩展，只改中台设置）。

平台的话题是官方发起的，名字必须和平台「话题选择」弹层里完全一致。
发布时的流程：点「点击添加话题」→ 搜索该话题 → 点结果行 → 确认提交；
搜不到只记一步 ok=false，**不会阻断发布**。

用法：
    python tools/guanghe_topics.py                       # 看当前话题
    python tools/guanghe_topics.py 秋冬时髦新穿搭          # 设置话题（也可 --set 话题名）
    python tools/guanghe_topics.py --off                  # 清空：发布时跳过选话题
    python tools/guanghe_topics.py --history              # 看最近发布用的话题（从执行日志里读）
"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine  # noqa: E402


def show(connection):
    topic = engine.guanghe_topic(connection)
    print(f"当前话题：{topic or '（空，发布时跳过选话题）'}")
    print("发布流程：点「点击添加话题」→ 搜索该话题 → 点结果行 → 确认提交")
    print("提示：话题名要去平台「话题选择」弹层里抄；中台读不到官方列表（要读列表得改扩展）")
    return topic


def history(connection):
    rows = connection.execute(
        "SELECT status, detail, created_at FROM execution_logs"
        " WHERE action LIKE '%话题%' ORDER BY created_at DESC LIMIT 15").fetchall()
    if not rows:
        print("还没有话题相关的执行记录（跑过一次光合发布会才有）")
        return
    print("最近 15 条话题执行记录：")
    for row in rows:
        print(f"  {row['created_at']} {row['status']}｜{str(row['detail'])[:100]}")


def main():
    args = sys.argv[1:]
    with db.connect() as connection:
        if not args:
            show(connection)
            return
        if args[0] in ("-h", "--help"):
            print(__doc__)
            return
        if args[0] == "--history":
            show(connection)
            print()
            history(connection)
            return
        if args[0] == "--off":
            topic = ""
        elif args[0] == "--set" and len(args) > 1:
            topic = args[1].strip()
        else:
            topic = args[0].strip()
        if len(topic) > 40:
            raise SystemExit("话题名最多 40 个字")
        if any(ord(char) < 32 for char in topic):
            raise SystemExit("话题名不能包含控制字符")
        db.set_setting(connection, "guanghe_topic", topic)
        db.log(connection, "local", "local", "设置光合话题", "成功",
               detail=(topic or "（已清空，发布时跳过选话题）"))
        print(f"已保存：{topic or '（空，发布时跳过选话题）'}")
        print("下一批光合发布就会用这个话题（已排队的任务也会读最新设置）")


if __name__ == "__main__":
    main()
