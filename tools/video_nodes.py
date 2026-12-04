"""用 `node ls` 看视频节点状态（排查生成卡住用）。"""

import io
import json
import subprocess
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BINARY = "tools/jimeng-canvas/bin/dreamina-canvas.exe"
PROJECT = "edd60577-f195-4efe-8322-72a08c3da479"


def run(*args):
    return subprocess.run([BINARY, *args, "--project-id", PROJECT, "--format", "json",
                           "--profile", "default", "--region", "cn", "--non-interactive"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


def main():
    result = run("node", "ls")
    if not result.stdout.strip():
        print("空输出；stderr:", (result.stderr or "")[:300])
        return
    try:
        data = json.loads(result.stdout)
    except ValueError:
        print("非 JSON：", result.stdout[:400])
        return
    payload = data.get("data") or {}
    items = payload.get("items") or payload.get("nodes") or []
    videos = [row for row in items if str(row.get("type")) == "video"]
    print(f"节点总数 {len(items)}，视频节点 {len(videos)}")
    for row in videos[-5:]:
        print(f"  {row.get('nodeId')} | {str(row.get('title'))[:16]} | {row.get('status')}")
    if videos:
        last = videos[-1]
        detail = run("node", "show", str(last.get("nodeId")))
        try:
            shown = json.loads(detail.stdout)
        except ValueError:
            print("show 非 JSON：", detail.stdout[:300])
            return
        node = (shown.get("data") or {}).get("node") or (shown.get("data") or {})
        print("\n最新视频节点:")
        print("  status =", node.get("status"))
        print("  error  =", json.dumps(node.get("error") or node.get("lastError") or "",
                                      ensure_ascii=False)[:300])
        print("  resources =", json.dumps(node.get("resources") or [], ensure_ascii=False)[:300])
        print("  generation =", json.dumps(node.get("generation") or {}, ensure_ascii=False)[:300])


if __name__ == "__main__":
    main()
