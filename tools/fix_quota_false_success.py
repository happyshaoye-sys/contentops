"""把被误标成「已提报」的额度失败任务纠正回失败（按执行日志里的 msgCode 判定）。"""

import json
import sqlite3
from datetime import datetime, timezone

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
now = datetime.now(timezone.utc).isoformat(timespec="seconds")

fixed = 0
for row in conn.execute(
        "SELECT rpa_id, result FROM rpa_queue WHERE action IN ('opportunity_api_submit','opportunity_submit')"
        " AND status='done'"):
    try:
        payload = json.loads(row["result"] or "{}")
    except (TypeError, ValueError):
        continue
    message = str(payload.get("message") or "")
    facts = payload.get("facts") or {}
    msg_code = str(facts.get("msgCode") or "")
    if "QUOTA_EXCEEDED" not in message and "QUOTA_EXCEEDED" not in msg_code:
        continue
    # 任务标记失败
    conn.execute("UPDATE rpa_queue SET status='failed', updated_at=? WHERE rpa_id=?", (now, row["rpa_id"]))
    # 对应商机改回 failed
    sub_id = (json.loads(conn.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?",
                                     (row["rpa_id"],)).fetchone()[0] or "{}")).get("submission_id")
    if sub_id:
        conn.execute(
            "UPDATE submissions SET status='failed', detail=json_set(COALESCE(NULLIF(detail,''),'{}'),"
            "'$.message', ?), updated_at=? WHERE submission_id=?",
            ("平台返回：本次提报超过今日额度，未提交成功", now, sub_id))
    fixed += 1
    print("纠正:", row["rpa_id"], str(message)[:80])
conn.commit()
print(f"共纠正 {fixed} 条")
