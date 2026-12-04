"""① 视频位判据补上 ImageItem / background-image（千牛有时把缩略图渲染成背景图，img 判据会漏）；
② 加 force：多个视频坑位时允许再挂一条，不被「已有视频」挡住。
"""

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


patch("product-page-extension/background.js", [
    # 判据：img/video 之外，ImageItem / 背景图也算已有视频
    ("""        const media = [...cell.querySelectorAll("img, video")].filter((node) => {
          const box = node.getBoundingClientRect();
          return box.width >= 40 && box.height >= 40;
        }).map((node) => ({tag: node.tagName.toLowerCase(),
          src: String(node.getAttribute("src") || "").slice(0, 90),
          w: Math.round(node.getBoundingClientRect().width)}));""",
     """        const media = [...cell.querySelectorAll("img, video")].filter((node) => {
          const box = node.getBoundingClientRect();
          return box.width >= 40 && box.height >= 40;
        }).map((node) => ({tag: node.tagName.toLowerCase(),
          src: String(node.getAttribute("src") || "").slice(0, 90),
          w: Math.round(node.getBoundingClientRect().width)}));
        // 千牛有时把视频缩略图渲染成 ImageItem 背景图，没有 <img>，光看 img 会漏判
        const boxes = [...cell.querySelectorAll("[class*='ImageItem'], [class*='imageItem'], [class*='multiMedia']")]
          .filter((node) => {
            const box = node.getBoundingClientRect();
            return box.width >= 40 && box.height >= 40;
          }).map((node) => ({tag: node.tagName.toLowerCase(),
            cls: String(node.className || "").slice(0, 40),
            bg: /background-image/.test(String(node.getAttribute("style") || "")
              + String((node.firstElementChild && node.firstElementChild.getAttribute
                && node.firstElementChild.getAttribute("style")) || ""))}));""",
     "media 判据"),
    ("""        return {ok: media.length > 0, has_video: media.length > 0, media, controls,""",
     """        const hasVideo = media.length > 0 || boxes.length > 0;
        return {ok: hasVideo, has_video: hasVideo, media, boxes, controls,""",
     "has_video 汇总"),
    # force：允许在已有视频的情况下再挂
    ("""    if (slotInfo.has_video) {
      await report(config, item.rpa_id, {""",
     """    if (slotInfo.has_video && payload.force) {
      progress("视频位幂等检查", true,
        `已有 ${(slotInfo.media || []).length + (slotInfo.boxes || []).length} 个视频，按 force 继续再挂一条`);
    } else if (slotInfo.has_video) {
      await report(config, item.rpa_id, {""",
     "force 分支"),
])

patch("contentops/engine.py", [
    ("""                               skip_upload=False, search_key="", pick_any=False):""",
     """                               skip_upload=False, search_key="", pick_any=False, force=False):""",
     "签名"),
    ("""    if pick_any:
        payload["pick_any"] = True""",
     """    if pick_any:
        payload["pick_any"] = True
    if force:
        payload["force"] = True""",
     "payload"),
])

patch("contentops/api.py", [
    ("""                search_key=str(payload.get("search_key") or ""),
                pick_any=bool(payload.get("pick_any")))""",
     """                search_key=str(payload.get("search_key") or ""),
                pick_any=bool(payload.get("pick_any")),
                force=bool(payload.get("force")))""",
     "attach-video 透传"),
])

patch("tools/attach_video.py", [
    ("""    parser.add_argument("--wait", type=int, default=300)""",
     """    parser.add_argument("--force", dest="force", action="store_true",
                        help="视频位已有视频也继续挂（商品有多个视频坑位时用）")
    parser.add_argument("--wait", type=int, default=300)""",
     "新参数"),
    ("""                    "pick_any": args.pick_any})""",
     """                    "pick_any": args.pick_any, "force": args.force})""",
     "请求体"),
])

print("done")
