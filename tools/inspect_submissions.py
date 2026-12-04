import sqlite3

c = sqlite3.connect(r"data/jobs.sqlite3")
c.row_factory = sqlite3.Row
print("按店铺/模块/状态：")
for row in c.execute("SELECT shop_id, module, status, COUNT(*) AS n FROM submissions GROUP BY shop_id, module, status"):
    print(" ", dict(row))
print("队列：", c.execute("SELECT COUNT(*) FROM rpa_queue").fetchone()[0])
print("最近 5 条：")
for row in c.execute("SELECT submission_id, target_key, status, match_count, page_index, updated_at"
                     " FROM submissions ORDER BY updated_at DESC LIMIT 5"):
    print(" ", dict(row))
print("设置里的读取条件：")
for row in c.execute("SELECT key, value FROM settings WHERE key LIKE 'opportunity_discover%' OR key LIKE 'opportunity_match%'"):
    print(" ", dict(row))
