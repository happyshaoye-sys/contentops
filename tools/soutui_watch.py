"""盯任务：把状态/步骤写到 data/_watch_<rpa>.txt（UTF-8），控制台只打 ASCII 摘要。"""

import json
import sys
from pathlib import Path

ROOT = Path(r"E:\06-运营\小插件\内容管理看板")
sys.path.insert(0, str(ROOT))

from contentops import db  # noqa: E402


def main():
    rpa_id = sys.argv[1]
    with db.connect() as connection:
        row = connection.execute(
            "SELECT status, action, result, updated_at FROM rpa_queue WHERE rpa_id=?",
            (rpa_id,)).fetchone()
    if row is None:
        print("no such job")
        return
    data = dict(row)
    try:
        result = json.loads(data["result"] or "{}")
    except ValueError:
        result = {}
    facts = result.get("facts") or {}
    steps = facts.get("steps") or []
    lines = [f"status={data['status']} action={data['action']} at={data['updated_at']}"]
    lines.append(f"state={result.get('state')}")
    lines.append(f"message={result.get('message')}")
    for key in ("uploaded", "linked", "submitted", "drawerFrameId", "payload_title", "shot"):
        if key in facts:
            lines.append(f"{key}={facts.get(key)}")
    for key in ("frames", "calls"):
        if isinstance(facts.get(key), list):
            lines.append(f"{key}: {len(facts[key])} rows")
    lines.append("-" * 50)
    for step in steps:
        flag = "OK " if step.get("ok") else "FAIL"
        lines.append(f"{flag} {step.get('name')}: {step.get('detail')}")
    if isinstance(facts.get("frames"), list):
        lines.append("-" * 50)
        for frame in facts["frames"]:
            lines.append(f"frame {frame.get('frameId')}: {frame.get('href')}")
    if isinstance(facts.get("calls"), list) and facts["calls"]:
        lines.append("-" * 50)
        for call in facts["calls"][-15:]:
            lines.append(f"{call.get('method')} {call.get('api')} {str(call.get('url'))[:140]}")
    out = ROOT / "data" / f"_watch_{rpa_id[:8]}.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    ok = sum(1 for step in steps if step.get("ok"))
    print(f"status={data['status']} steps={len(steps)} ok={ok} state={result.get('state')} "
          f"uploaded={facts.get('uploaded')} submitted={facts.get('submitted')}")


if __name__ == "__main__":
    main()
