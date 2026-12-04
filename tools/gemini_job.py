"""看最近的 Gemini 视频任务（RPA）与它的逐步回执。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402


def main():
    show_steps = "--steps" in sys.argv
    with db.connect() as connection:
        row = connection.execute(
            "SELECT rpa_id, status, payload, result, created_at, updated_at FROM rpa_queue"
            " WHERE action='gemini_video' ORDER BY created_at DESC LIMIT 1").fetchone()
    if row is None:
        print("还没有 gemini_video 任务")
        return
    data = dict(row)
    payload = json.loads(data["payload"] or "{}")
    try:
        result = json.loads(data["result"] or "{}")
    except ValueError:
        result = {}
    print(f"{data['rpa_id']}｜{data['status']}｜{data['created_at']} → {data['updated_at']}")
    print("payload:", {key: str(value)[:60] for key, value in payload.items()
                       if key in ("run_id", "product_id", "idx", "prompt", "download_dir")})
    print("state:", result.get("state"), "|", str(result.get("message"))[:160])
    steps = (result.get("facts") or {}).get("steps") or []
    if steps:
        print("--- steps ---")
        for step in steps if show_steps else steps[-12:]:
            print(("OK " if step.get("ok") else "NO "), step.get("name"), "||",
                  str(step.get("detail"))[:150])


if __name__ == "__main__":
    main()
