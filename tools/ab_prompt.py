"""人物款 prompt 新旧版对比出图（控制变量 + 盲评）。

为什么要有它：2026-12-15 恢复人物款质感词后，拿两篇线上帖比较新旧效果，
但两篇的场景句不同（黄昏台阶 vs 健身房），场景对画面的影响远大于 prompt 版本，
根本分不清差异是谁带来的。这个工具保证：同商品、同主图、同场景句、同模型参数，
**唯一的变量是 prompt 版本**（12-09 旧版 vs 12-15 新版）。

安全边界：
  - 数据库只读（mode=ro），不建批次、不改帖子；产物只落 data/output/buyershow/ab-*/
  - 默认 dry-run，只打印 prompt 和调用计划；加 --go 才真的调即梦、花积分
  - 生成前自检：工具拼出的新旧 prompt 必须和库里线上帖实际发出去的逐字一致，否则直接退出

跑法（必须在你自己的桌面终端里，沙箱里起即梦 CLI 会 WinError 5；别和线上批次同时跑）：
    D:\\python\\python.exe tools\\ab_prompt.py                 # dry-run
    D:\\python\\python.exe tools\\ab_prompt.py --go            # 真出图
    D:\\python\\python.exe tools\\ab_prompt.py --go --rounds 2 --count 4
"""
import argparse
import html
import io
import json
import random
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, jimeng_image  # noqa: E402

PRODUCT = "1097022831204"
# 线上对照帖：(run_id, idx, 用的是哪版 prompt)。场景句从这两篇读，自检也拿它们做基准
REFERENCE_POSTS = [
    ("bs-1797320350-38f2cd43", 1, "old"),   # 15:39 老进程出的，黄昏台阶
    ("bs-1797320689-50d1f5c3", 1, "new"),   # 15:44 新进程出的，健身房更衣区
]


def old_build_prompt(scene, style_extra=""):
    """12-09 ~ 12-15 线上人物款 prompt，逐字冻结（来源：buyershow.py.before-prompt-fix.bak）。

    冻结在这里而不是 import .bak：.bak 随时可能被清理，对比基准不能跟着消失。
    """
    prompt = str((scene or {}).get("en") or (scene or {}).get("zh") or "").strip()
    if not prompt:
        raise RuntimeError("场景为空，无法出图")
    full_prompt = (
        "真人穿着参考款的生活照。参考图只用于还原商品的版型、颜色、面料和工艺，"
        "不沿用参考图的人物、背景或灯光。"
        "按下方场景描述的机位和取景拍摄，默认用手机主摄 1× 随手拍，"
        "保留自然景深、真实肤质和面料纹理。"
        "用场景里已有的光源照亮人物和衣服，让脸、衣服和周围物件的受光方向、色温与阴影一致。"
        "阴天散射光下保留柔和阴影；如果场景有窗光，朝窗一侧较亮，背窗一侧自然暗下来。"
        "如果同时有暖色灯光，暖色集中在灯具附近。保留下巴、领口和褶皱的自然阴影，"
        "避免摄影棚式的正面补光。"
        f"\n\n场景：{prompt}"
    )
    full_prompt += (
        " Not a studio render, no text overlay, no watermark."
        "\n画面中不要出现任何文字、字母、品牌字样、logo、价格、折扣标签、"
        "促销贴纸、横幅、水印、二维码；参考图里的促销信息一律不要画进结果，"
        "只还原商品本身的款式、颜色、面料和工艺细节。"
    )
    if style_extra:
        full_prompt += f"\n{style_extra}"
    return full_prompt


def new_build_prompt(seed_run_id, product_id, idx, scene, style_extra=""):
    return buyershow.build_prompt(seed_run_id, product_id, idx, "model", scene, style_extra)


def load_reference(con, run_id, idx):
    item = con.execute("SELECT * FROM buyershow_items WHERE run_id=? AND product_id=?",
                       (run_id, PRODUCT)).fetchone()
    post = con.execute("SELECT image_prompt FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
                       (run_id, PRODUCT, idx)).fetchone()
    run = con.execute("SELECT shop_id, style FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if item is None or post is None or run is None:
        raise SystemExit(f"[FAIL] 库里找不到对照帖 {run_id} p{idx}")
    if run["style"] != "model":
        raise SystemExit(f"[FAIL] {run_id} 不是人物款（style={run['style']}）")
    scenes = json.loads(item["scenes"] or "[]")
    scene = scenes[idx - 1] if len(scenes) >= idx else (scenes[-1] if scenes else {})
    return {"run_id": run_id, "idx": idx, "scene": scene, "stored": post["image_prompt"] or "",
            "shop_id": str(run["shop_id"] or ""), "input_oss_key": item["input_oss_key"]}


def self_check(refs, style_extra):
    """工具拼出来的 prompt 必须和线上实际发出去的逐字一致，否则对比没有意义。"""
    ok = True
    for (run_id, idx, version), ref in zip(REFERENCE_POSTS, refs):
        if version == "old":
            rebuilt = old_build_prompt(ref["scene"], style_extra)
        else:
            rebuilt = new_build_prompt(run_id, PRODUCT, idx, ref["scene"], style_extra)
        same = rebuilt == ref["stored"]
        ok &= same
        print(f"  {'✅' if same else '❌'} {version} 版重建 == 库里 {run_id} p{idx} 的 image_prompt"
              f"（{len(rebuilt)} / {len(ref['stored'])} 字）")
        if not same:
            for i, (a, b) in enumerate(zip(rebuilt, ref["stored"])):
                if a != b:
                    print(f"     第 {i} 字起不同：工具「{rebuilt[i:i + 30]}」 vs 库「{ref['stored'][i:i + 30]}」")
                    break
    return ok


def generate_one(project, resource, prompt, gen, count, folder, stem):
    def _series():
        result = jimeng_image.generate(prompt, resource, count=count, title=f"AB {stem}",
                                       project=project, model=gen["model"], ratio=gen["ratio"],
                                       resolution=gen["resolution"])
        saved = []
        for n, rid in enumerate(result["resource_ids"][:count], 1):
            target = folder / f"{stem}-{n}.jpg"
            if target.exists():
                target.unlink()
            one = jimeng_image.download(rid, target, project=project)
            saved.append(Path(buyershow._as_jpeg(one.get("path"))))
        return saved, int(result.get("max_credits") or 0)
    return buyershow._jimeng_call(_series)


def write_index(folder, rows):
    """盲评页：每行一组（同场景同轮），左右是 X/Y，不显示新旧。"""
    parts = ["<!doctype html><meta charset='utf-8'><title>prompt 盲评</title>",
             "<style>body{font-family:sans-serif;margin:16px}h3{margin:24px 0 6px}"
             ".pair{display:flex;gap:16px}.side{flex:1}.side img{width:24%;margin-right:1%}"
             "p.scene{color:#555;font-size:13px}</style>",
             "<h2>人物款 prompt 盲评：每组选「更像买家随手拍」的一边（X 或 Y），记下组号</h2>"]
    for row in rows:
        parts.append(f"<h3>组 {row['group']}</h3><p class='scene'>{html.escape(row['scene_en'])}</p><div class='pair'>")
        for label in ("X", "Y"):
            imgs = "".join(f"<img src='{html.escape(p)}'>" for p in row["files"][label])
            parts.append(f"<div class='side'><b>{label}</b><br>{imgs}</div>")
        parts.append("</div>")
    (folder / "index.html").write_text("\n".join(parts), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--go", action="store_true", help="真的调即梦出图（会花积分）")
    parser.add_argument("--rounds", type=int, default=1, help="每个场景重复几轮（默认 1）")
    parser.add_argument("--count", type=int, default=4, help="每次出几张（默认 4，和线上一致）")
    args = parser.parse_args()

    con = sqlite3.connect(f"file:{ROOT / 'data' / 'jobs.sqlite3'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    gen = buyershow.gen_settings(con)
    print(f"即梦参数：model={gen['model']} ratio={gen['ratio']} resolution={gen['resolution']} "
          f"style_extra={gen['style_extra']!r}")

    refs = [load_reference(con, run_id, idx) for run_id, idx, _ in REFERENCE_POSTS]
    print("\n=========== 自检：工具 prompt 与线上逐字一致 ===========")
    if not self_check(refs, gen["style_extra"]):
        raise SystemExit("[FAIL] 自检没过，不出图（对比基准和线上不一致，结果没有意义）")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rng = random.Random()
    plan = []
    group = 0
    for s_no, ref in enumerate(refs, 1):
        for r_no in range(1, args.rounds + 1):
            group += 1
            seed_run_id = f"ab-{stamp}-s{s_no}-r{r_no}"
            prompts = {"old": old_build_prompt(ref["scene"], gen["style_extra"]),
                       "new": new_build_prompt(seed_run_id, PRODUCT, 1, ref["scene"], gen["style_extra"])}
            look = next((l for l in buyershow.MODEL_LOOKS if l in prompts["new"]), "?")
            # 轮流先后顺序，抵消即梦侧可能的时间漂移
            order = ["old", "new"] if group % 2 else ["new", "old"]
            labels = ["X", "Y"]
            rng.shuffle(labels)
            plan.append({"group": group, "scene_no": s_no, "round": r_no, "seed_run_id": seed_run_id,
                         "scene_en": ref["scene"].get("en") or ref["scene"].get("zh") or "",
                         "look": look, "order": order, "prompts": prompts,
                         "label_of": {"old": labels[0], "new": labels[1]}})

    print(f"\n=========== 计划：{len(plan)} 组 × 2 版 = {len(plan) * 2} 次即梦调用，每次 {args.count} 张 ===========")
    for row in plan:
        print(f"  组 {row['group']}｜场景 {row['scene_no']} 第 {row['round']} 轮｜新版质感词：{row['look']}｜先跑 {row['order'][0]}")
        print(f"     场景：{row['scene_en'][:90]}…")
    if not args.go:
        print("\n--- 示例（组 1）旧版 prompt ---\n" + plan[0]["prompts"]["old"])
        print("\n--- 示例（组 1）新版 prompt ---\n" + plan[0]["prompts"]["new"])
        print("\n[DRY-RUN] 没有调用即梦。确认无误后加 --go 真跑。")
        return 0

    ref_source = buyershow.resolve_main_image(PRODUCT, refs[0]["shop_id"])
    if not ref_source:
        raise SystemExit("[FAIL] 素材库里找不到这个商品的主图（resolve_main_image 返回空）")
    print(f"\n主图：{ref_source}")
    project = buyershow.imagegen_project_id(con)
    folder = jimeng_image.make_run_dir(f"ab-{stamp}")
    resource = buyershow._jimeng_call(
        lambda: jimeng_image.upload_reference(ref_source, project=project, name=f"{PRODUCT}-ab"))

    total_credits = 0
    index_rows = []
    for row in plan:
        files = {}
        for version in row["order"]:
            label = row["label_of"][version]
            stem = f"g{row['group']}-{label}"
            print(f"  组 {row['group']} {label} 出图中…", flush=True)
            started = time.time()
            saved, credits = generate_one(project, resource, row["prompts"][version], gen, args.count,
                                          folder, stem)
            total_credits += credits
            files[label] = [p.name for p in saved]
            print(f"    完成 {len(saved)} 张，{time.time() - started:.0f}s，积分上限 {credits}")
        index_rows.append({"group": row["group"], "scene_en": row["scene_en"], "files": files})
        # 每组跑完就落一次，中途失败也不丢已出的图
        (folder / "key.json").write_text(json.dumps(
            [{k: r[k] for k in ("group", "scene_no", "round", "seed_run_id", "look", "label_of", "prompts")}
             for r in plan[:len(index_rows)]], ensure_ascii=False, indent=2), encoding="utf-8")
        write_index(folder, index_rows)

    print(f"\n[DONE] {folder}")
    print(f"  盲评页：{folder / 'index.html'}（发给运营，别给 key.json）")
    print(f"  答案：  {folder / 'key.json'}")
    print(f"  积分上限合计：{total_credits}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
