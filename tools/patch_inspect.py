"""加一个 --inspect（只查不挂）：弹层里按关键词搜完，把结果卡片的名字/title/alt 全 dump 进回执，
不做选中、不提交。用来核对「视频ID ↔ 素材名」的对应关系。

同时修一处取证口径：`勾选成片` 里的 grid 是列表前几张卡的文案，不是选中的那张；
选中卡片的真实文案在 facts.card_pick.staged 里。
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


patch("contentops/engine.py", [
    ("""                               skip_upload=False, search_key="", pick_any=False, force=False):""",
     """                               skip_upload=False, search_key="", pick_any=False, force=False,
                               inspect_only=False):""", "签名"),
    ("""    if force:
        payload["force"] = True""",
     """    if force:
        payload["force"] = True
    if inspect_only:
        payload["inspect_only"] = True""", "payload"),
])

patch("contentops/api.py", [
    ("""                force=bool(payload.get("force")))""",
     """                force=bool(payload.get("force")),
                inspect_only=bool(payload.get("inspect_only")))""", "透传"),
])

patch("tools/attach_video.py", [
    ("""    parser.add_argument("--force", dest="force", action="store_true",""",
     """    parser.add_argument("--inspect", dest="inspect_only", action="store_true",
                        help="只搜不挂：把搜到的卡片名字 dump 出来就结束")
    parser.add_argument("--force", dest="force", action="store_true",""", "新参数"),
    ("""                    "pick_any": args.pick_any, "force": args.force})""",
     """                    "pick_any": args.pick_any, "force": args.force,
                    "inspect_only": args.inspect_only})""", "请求体"),
])

patch("product-page-extension/background.js", [
    ("""    let searchTries = 0;
    let listLoadedOnce = false;""",
     """    let searchTries = 0;
    let listLoadedOnce = false;
    let lastSearchWord = "";""", "lastSearchWord"),
    ("""        const searchWord = videoFirst""",
     """        const searchWord = videoFirst""", "（占位）"),
    ("""        await new Promise((resolve) => setTimeout(resolve, 2800));
        const after = await readDialog();""",
     """        lastSearchWord = searchWord;
        await new Promise((resolve) => setTimeout(resolve, 2800));
        // --inspect：只把搜到的卡片名字 dump 出来，不选不传
        if (payload.inspect_only) {
          const dumped = await chrome.scripting.executeScript({
            target: {tabId, allFrames: true},
            func: () => {
              if (!/video-selector/.test(location.href)) return null;
              const textOf = (node) => (node && node.innerText ? node.innerText : "").replace(/\\s+/g, " ").trim();
              const cards = [...document.querySelectorAll(
                "[class*='videoItem'], [class*='card'], [class*='Card'], [class*='item']")]
                .filter((node) => {
                  const box = node.getBoundingClientRect();
                  return box.width >= 100 && box.height >= 100;
                })
                .map((node) => ({
                  text: textOf(node).slice(0, 40),
                  titles: [...node.querySelectorAll("[title], img[alt]")]
                    .map((child) => String(child.getAttribute("title") || child.getAttribute("alt") || ""))
                    .filter(Boolean).slice(0, 3),
                  cls: String(node.className || "").slice(0, 40)}))
                .filter((row) => row.text)
                .slice(0, 12);
              return {cards, at: location.href.slice(0, 70)};
            },
          }).then((rows) => (rows || []).map((row) => row.result).find(Boolean) || {})
            .catch(() => ({}));
          await report(config, item.rpa_id, {
            state: "ok",
            message: `只查不挂：按「${lastSearchWord}」搜到 ${(dumped.cards || []).length} 张卡片`,
            facts: {inspect_only: true, search_word: lastSearchWord, dumped},
          });
          return;
        }
        const after = await readDialog();""", "inspect 分支"),
])
print("done")
