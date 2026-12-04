"""把某个即梦视频节点下载到指定批次，并回写 video_key / 归档 / 登记仓库。

用于「即梦已出片但下载那步报冲突」的补救（不重新生成、不扣积分）。

用法：
  python tools/video_from_node.py <node_id> <run_id> <product_id> <idx>
"""

import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import archive, db, jimeng_image, videos  # noqa: E402

BINARY = "tools/jimeng-canvas/bin/dreamina-canvas.exe"
PROJECT = "edd60577-f195-4efe-8322-72a08c3da479"


def node_resources(node_id):
    result = subprocess.run(
        [BINARY, "node", "show", "--node-id", str(node_id), "--project-id", PROJECT,
         "--format", "json", "--profile", "default", "--region", "cn", "--non-interactive"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    data = json.loads(result.stdout or "{}")
    payload = data.get("data") or {}
    for row in payload.get("nodes") or []:
        node = (row or {}).get("node") or {}
        if node.get("nodeId") == node_id:
            return node
    return {}


def main():
    if len(sys.argv) < 5:
        print("用法：python tools/video_from_node.py <node_id> <run_id> <product_id> <idx>")
        return 1
    node_id, run_id, product_id, idx = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
    node = node_resources(node_id)
    if not node:
        print("找不到节点", node_id)
        return 1
    resources = [row.get("resourceId") for row in (node.get("resources") or [])
                 if isinstance(row, dict) and row.get("resourceId")]
    if not resources:
        print("该节点没有产物（status =", node.get("status"), "）")
        return 1
    prompt = str((node.get("generation") or {}).get("prompt") or "")
    folder = Path("data/output/buyershow") / run_id / "video"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{product_id}-p{idx}-{node_id[-6:]}.mp4"
    saved = jimeng_image.download(resources[0], target, project=jimeng_image.project_id())
    path = saved["path"]
    print("已下载:", path, path.stat().st_size // 1024, "KB")
    relative = path.resolve().relative_to(Path.cwd().resolve()).as_posix()
    key = f"local:{relative}"
    with db.connect() as connection:
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        shop_id = str(dict(run)["shop_id"]) if run is not None else ""
        info = archive.archive_images(connection, shop_id=shop_id, product_id=product_id,
                                     paths=[path], run_id=run_id)
        connection.execute(
            "UPDATE buyershow_posts SET video_key=?, video_status='ready', video_archive_dir=?,"
            " video_prompt=?, error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
            (key, str(info.get("dir") or ""), prompt, db.now(), run_id, product_id, idx))
        videos.register(connection, path=key, run_id=run_id, product_id=product_id, idx=idx,
                        archive_dir=str(info.get("dir") or ""), source="jimeng",
                        prompt=prompt, note=f"即梦节点 {node_id} 补下载")
    print("已回写 video_key =", key)
    print("归档目录 =", info.get("dir"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
