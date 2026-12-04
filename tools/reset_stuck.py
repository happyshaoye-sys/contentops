import sys
sys.path.insert(0, r"E:\06-运营\小插件\内容管理看板")
from contentops import db

with db.connect() as c:
    changed = c.execute(
        "UPDATE tasks SET status='pending', retry_count=0, notes='' "
        "WHERE status IN ('generating','fetching') AND generator<>'jimeng'"
    ).rowcount
    print("reset", changed)
    for row in c.execute("SELECT batch_id, status FROM tasks WHERE batch_id LIKE 'SMOKE%'"):
        print(dict(row))
