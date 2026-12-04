"""扫即梦画布里「已生成但本地没落盘」的视频，补下载（不重新生成、不扣积分）。

即梦里 `seedance_2.5` 的产物有两种找回方式：
  1. `node ls --type video --status success` 拿到节点 → `node show` 取 resources[].resourceId；
  2. 直接 `resource download <resourceId>`（我们靠这个把产物拉到本地）。

用法：
  python tools/video_recover.py            # 只看扫到什么
  python tools/video_recover.py --download # 真的下载到 data/output/buyershow/_recovered/video
"""

import io
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import jimeng_image  # noqa: E402

BINARY = "tools/jimeng-canvas/bin/dreamina-canvas.exe"
PROJECT = "edd60577-f195-4efe-8322-72a08c3da479"
TARGET = Path("data/output/buyershow/_recovered/video")


def run(*args):
    result = subprocess.run(
        [BINARY, *args, "--project-id", PROJECT, "--format", "json", "--profile", "default",
         "--region", "cn", "--non-interactive"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    try:
        return json.loads(result.stdout or "{}")
    except ValueError:
        return {"_raw": (result.stdout or "")[:300], "_err": (result.stderr or "")[:300]}


def main():
    download = "--download" in sys.argv
    listing = run("node", "ls", "--type", "video")
    payload = listing.get("data") or {}
    items = payload.get("items") or []
    print(f"画布里的视频节点：{len(items)} 条")
    found = []
    for item in items:
        node_id, status, title = item.get("nodeId"), item.get("status"), item.get("title")
        if status != "success":
            print(f"  - {node_id}｜{title}｜状态 {status}（跳过）")
            continue
        detail = run("node", "show", "--node-id", str(node_id))
        data = detail.get("data") or {}
        node = data.get("node") or {}
        for row in data.get("nodes") or []:
            if isinstance(row, dict) and (row.get("node") or {}).get("nodeId") == node_id:
                node = row["node"]
                break
        if not node:
            node = next((row.get("node") for row in data.get("nodes") or []
                         if isinstance(row, dict) and row.get("node")), {})
        resources = [row.get("resourceId") for row in (node.get("resources") or [])
                     if isinstance(row, dict) and row.get("resourceId")]
        refs = [row.get("id") for row in ((node.get("generation") or {}).get("references") or [])
                if isinstance(row, dict) and row.get("id")]
        print(f"  - {node_id}｜{title}｜resources={resources}｜refs={refs[:1]}")
        for resource in resources:
            found.append({"node_id": node_id, "title": title, "resource_id": resource,
                          "ref": refs[0] if refs else ""})
    if not found:
        print("\n没有可恢复的产物")
        return 0
    print(f"\n共 {len(found)} 个视频资源。")
    if not download:
        print("（只预览；加 --download 才会真的下载）")
        return 0
    TARGET.mkdir(parents=True, exist_ok=True)
    project = jimeng_image.project_id()
    local = {path.name for path in TARGET.glob("*.mp4")}
    from contentops import db, videos as videos_module
    for row in found:
        name = f"{row['resource_id'][:8]}-{str(row['title'])[:12]}.mp4"
        target = TARGET / name
        if name not in local:
            try:
                saved = jimeng_image.download(row["resource_id"], target, project=project)
                target = saved["path"]
                print("  已下载", target.name, target.stat().st_size // 1024, "KB")
            except Exception as error:  # noqa: BLE001
                print("  下载失败", row["resource_id"], str(error)[:120])
                continue
        else:
            print("  已存在", name)
        # 登记进视频仓库（没有批次信息，只做备份展示，不能自动发布）
        try:
            poster_key = ""
            if row.get("ref"):
                # 用即梦里该节点的首帧参考图当封面（不用 ffmpeg 抽帧）
                poster_path = TARGET / f"{target.stem}-poster.png"
                try:
                    if not poster_path.is_file():
                        jimeng_image.download(row["ref"], poster_path, project=project)
                    poster_key = "local:" + poster_path.resolve().relative_to(
                        Path.cwd().resolve()).as_posix()
                except Exception:  # noqa: BLE001
                    poster_key = ""
            with db.connect() as connection:
                video_id = videos_module.register(
                    connection,
                    path="local:" + target.resolve().relative_to(
                        Path.cwd().resolve()).as_posix(),
                    source="jimeng", note=f"即梦画布补下载（节点 {row['node_id']}，无批次）",
                    poster=poster_key)
            print("    已登记仓库:", video_id, "｜封面", "有" if poster_key else "无")
        except Exception as error:  # noqa: BLE001
            print("    登记失败:", str(error)[:120])
    return 0


if __name__ == "__main__":
    sys.exit(main())
