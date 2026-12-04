"""修正 readiness_checks 因位置参数写入错位的历史数据。

旧实现用位置参数插入，而这张表在迁移后列顺序变为：
shop_id, module, check_item, result, evidence, checked_at, fallback_behavior, blocker_reason, owner, planned_resolve_date
导致旧数据的 fallback_behavior 落到了 checked_at、时间戳落到了 planned_resolve_date。
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from contentops import db

STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def main():
    fixed = 0
    with db.connect() as connection:
        rows = connection.execute(
            """SELECT shop_id, module, check_item, result, evidence, checked_at, fallback_behavior,
            blocker_reason, owner, planned_resolve_date FROM readiness_checks""").fetchall()
        for row in rows:
            checked_at = (row["checked_at"] or "").strip()
            planned = (row["planned_resolve_date"] or "").strip()
            fallback = (row["fallback_behavior"] or "").strip()
            owner = (row["owner"] or "").strip()
            blocker = (row["blocker_reason"] or "").strip()
            updates = {}
            if checked_at and not STAMP.match(checked_at):
                # 旧数据的 fallback 文本被写进了 checked_at
                if not fallback:
                    updates["fallback_behavior"] = checked_at
                updates["checked_at"] = planned if STAMP.match(planned) else ""
                updates["planned_resolve_date"] = ""
            if STAMP.match(planned):
                updates["planned_resolve_date"] = ""
            if not DATE.match(planned) and planned and not STAMP.match(planned):
                updates["planned_resolve_date"] = planned[:10]
            for field, value in (("owner", owner), ("blocker_reason", blocker)):
                if STAMP.match(value) or DATE.match(value):
                    updates[field] = ""
            if not updates:
                continue
            assignments = ", ".join(f"{key}=?" for key in updates)
            connection.execute(
                f"UPDATE readiness_checks SET {assignments} WHERE shop_id=? AND module=? AND check_item=?",
                (*updates.values(), row["shop_id"], row["module"], row["check_item"]))
            fixed += 1
    print(f"修正 {fixed} 行")


if __name__ == "__main__":
    main()
    # 顺带补齐空掉的降级行为（模板里有默认文案）
    from contentops.bootstrap import READINESS_TEMPLATE

    filled = 0
    with db.connect() as connection:
        for module, items in READINESS_TEMPLATE.items():
            for index, (_result, _evidence, fallback) in items.items():
                if not fallback:
                    continue
                filled += connection.execute(
                    """UPDATE readiness_checks SET fallback_behavior=?
                    WHERE module=? AND check_item=? AND (fallback_behavior IS NULL OR fallback_behavior='')""",
                    (fallback, module, index)).rowcount
    print(f"补齐降级行为 {filled} 行")
