"""修复历史数据里被按字符拆开的 topics：

存坏的样子是 ["#","显","瘦","牛","仔","裤"," ","#","阔","腿"]；原串是 "#显瘦牛仔裤 #阔腿"。
还原：把数组 join 回字符串，再按 # 切。只处理「元素都是单字符」的脏数据。
"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def looks_splitted(value):
    if not isinstance(value, list) or len(value) < 2:
        return False
    return all(len(str(item)) <= 1 for item in value)


def repair(value):
    if not looks_splitted(value):
        return value, False
    joined = "".join(str(item) for item in value)
    tags = [part.strip() for part in joined.replace("#", " #").split() if part.strip() and part.strip() != "#"]
    return tags, True


connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
fixed_posts = fixed_items = 0

for row in connection.execute("SELECT run_id, product_id, idx, topics FROM buyershow_posts").fetchall():
    try:
        topics = json.loads(row["topics"] or "[]")
    except json.JSONDecodeError:
        continue
    repaired, changed = repair(topics)
    if changed:
        connection.execute(
            "UPDATE buyershow_posts SET topics=? WHERE run_id=? AND product_id=? AND idx=?",
            (json.dumps(repaired, ensure_ascii=False), row["run_id"], row["product_id"], row["idx"]))
        fixed_posts += 1

for row in connection.execute("SELECT run_id, product_id, copies FROM buyershow_items").fetchall():
    try:
        copies = json.loads(row["copies"] or "[]")
    except json.JSONDecodeError:
        continue
    changed = False
    for item in copies:
        if isinstance(item, dict):
            repaired, did = repair(item.get("topics"))
            if did:
                item["topics"] = repaired
                changed = True
    if changed:
        connection.execute("UPDATE buyershow_items SET copies=? WHERE run_id=? AND product_id=?",
                           (json.dumps(copies, ensure_ascii=False), row["run_id"], row["product_id"]))
        fixed_items += 1

connection.commit()
connection.close()
print(f"修复 buyershow_posts {fixed_posts} 行 / buyershow_items {fixed_items} 行")
