"""看一条任务（或最近一条）的执行进度：最终回执 facts.steps 或运行中的 progress。

用法：
    python tools/job_progress.py            # 最近一条
    python tools/job_progress.py <rpa_id>

输出同时写到 data/_progress_<id8>.txt（UTF-8），控制台不乱码。
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    want = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    with db.connect() as connection:
        if want:
            row = connection.execute("SELECT * FROM rpa_queue WHERE rpa_id LIKE ?",
                                     (f"{want}%",)).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM rpa_queue ORDER BY created_at DESC LIMIT 1").fetchone()
    if row is None:
        print("没有这条任务")
        return 1
    data = json.loads(dict(row).get("result") or "{}")
    facts = data.get("facts") or {}
    steps = facts.get("steps") or data.get("progress") or []
    lines = [f"任务 {row['rpa_id'][:8]} {row['action']} status={row['status']}",
             f"state={data.get('state')} message={data.get('message')}",
             "=" * 60]
    for step in steps:
        lines.append(("OK " if step.get("ok") else "NO ")
                     + f"{step.get('name')}: {step.get('detail')}")
    out = ROOT / "data" / f"_progress_{row['rpa_id'][:8]}.txt"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out}（{len(steps)} 步，status={row['status']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
