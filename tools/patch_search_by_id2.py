"""把 search_key / pick_any 从 API 一路传到扩展：engine / api / 工具脚本。"""

import io
import pathlib
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")


def patch(path, pairs):
    file = pathlib.Path(path)
    text = file.read_text(encoding="utf-8")
    for old, new, label in pairs:
        assert old in text, f"{path} 锚点没找到：{label}"
        text = text.replace(old, new, 1)
        print(f"  ✓ {path} {label}")
    file.write_text(text, encoding="utf-8")


patch("contentops/engine.py", [
    ("""def enqueue_attach_basic_video(connection, shop_id, product_id, video_path, task_id="", video_name="",
                               skip_upload=False):""",
     """def enqueue_attach_basic_video(connection, shop_id, product_id, video_path, task_id="", video_name="",
                               skip_upload=False, search_key="", pick_any=False):""",
     "签名"),
    ("""    if skip_upload:
        payload["skip_upload"] = True""",
     """    if skip_upload:
        payload["skip_upload"] = True
    if search_key:
        payload["search_key"] = str(search_key)[:60]
    if pick_any:
        payload["pick_any"] = True""",
     "payload"),
])

patch("contentops/api.py", [
    ("""                video_name=str(payload.get("video_name") or ""),
                skip_upload=bool(payload.get("skip_upload")))""",
     """                video_name=str(payload.get("video_name") or ""),
                skip_upload=bool(payload.get("skip_upload")),
                search_key=str(payload.get("search_key") or ""),
                pick_any=bool(payload.get("pick_any")))""",
     "attach-video 透传"),
])

patch("tools/attach_video.py", [
    ("""    parser.add_argument("--wait", type=int, default=300)""",
     """    parser.add_argument("--search-key", dest="search_key", default="",
                        help="弹层搜索框里填什么（默认商品ID；按视频ID找素材时填视频ID）")
    parser.add_argument("--pick-any", dest="pick_any", action="store_true",
                        help="不按文件名匹配卡片，直接挑第一条正经卡片（配合 --search-key 用）")
    parser.add_argument("--wait", type=int, default=300)""",
     "新参数"),
    ("""                    "video_name": args.name, "upload_first": args.upload_first,
                    "skip_upload": args.skip_upload})""",
     """                    "video_name": args.name, "upload_first": args.upload_first,
                    "skip_upload": args.skip_upload, "search_key": args.search_key,
                    "pick_any": args.pick_any})""",
     "请求体"),
])

print("done")
