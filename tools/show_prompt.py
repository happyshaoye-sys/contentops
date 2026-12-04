"""看「买家秀」真正发给即梦的出图提示词（不花积分、不触发生成）。

用法：
  python tools/show_prompt.py                              # 最近一批挑 2 篇
  python tools/show_prompt.py --run bs-xxxx --limit 5
  python tools/show_prompt.py --run bs-xxxx --pid 1025600663259 --idx 1

`image_prompt` 是 2026-12-03 新加的列：**生成时原样落库**，所以新批次能逐字看到发出去的那句。
老批次没有这一列内容，就只打场景句，并在末尾说明后缀来自 `contentops/buyershow.py`。
"""

import argparse
import io
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

DB = ROOT / "data" / "jobs.sqlite3"
SETTING_KEYS = ("buyershow_jimeng_model", "buyershow_gen_ratio", "buyershow_gen_resolution",
                "buyershow_style_extra", "buyershow_text_provider", "buyershow_provider")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default="")
    parser.add_argument("--pid", default="")
    parser.add_argument("--idx", type=int, default=0)
    parser.add_argument("--limit", type=int, default=2)
    args = parser.parse_args()

    connection = sqlite3.connect(DB, timeout=20)
    connection.row_factory = sqlite3.Row

    print("== 当前出图参数（settings）==")
    for key in SETTING_KEYS:
        row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        print(f"  {key} = {row['value'] if row else '(默认)'}")

    run_id = args.run
    if not run_id:
        row = connection.execute(
            "SELECT run_id FROM buyershow_runs ORDER BY created_at DESC LIMIT 1").fetchone()
        run_id = row["run_id"] if row else ""
    if not run_id:
        raise SystemExit("没有批次")
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise SystemExit(f"批次 {run_id} 不存在")
    print(f"\n== 批次 {run_id}｜style={run['style']}｜provider={run['provider']}"
          f"｜每商品篇数={run['count']}｜用户 prompts={run['prompts'] or '[]'} ==")

    sql = "SELECT * FROM buyershow_posts WHERE run_id=?"
    params = [run_id]
    if args.pid:
        sql += " AND product_id=?"
        params.append(args.pid)
    if args.idx:
        sql += " AND idx=?"
        params.append(args.idx)
    sql += " ORDER BY product_id, idx"
    posts = [dict(row) for row in connection.execute(sql, params)]
    posts = posts[:1] if (args.pid and args.idx) else posts[:max(1, args.limit)]

    stored = 0
    for post in posts:
        print("=" * 100)
        print(f"商品 {post['product_id']} 第 {post['idx']} 篇｜状态 {post['status']}"
              f"｜更新 {post['updated_at']}")
        item = connection.execute(
            "SELECT scenes FROM buyershow_items WHERE run_id=? AND product_id=?",
            (run_id, post["product_id"])).fetchone()
        scenes = json.loads((item["scenes"] if item else "[]") or "[]")
        index = int(post["idx"]) - 1
        scene = scenes[index] if len(scenes) > index else (scenes[-1] if scenes else {})
        if scene:
            print("-- 场景轴：", json.dumps(scene.get("axes") or {}, ensure_ascii=False))
            print("-- 场景中文：", str(scene.get("zh") or "")[:220])
        prompt = str(post.get("image_prompt") or "")
        if prompt:
            stored += 1
            print("-- 实际发给即梦的 prompt（库里逐字存的）：")
            print(prompt)
        else:
            print("-- 这篇生成时还没落 image_prompt（该功能 2026-12-03 晚才加）")
            print("-- 当时的场景句（en 才是喂给模型的）：")
            print(str(scene.get("en") or scene.get("zh") or ""))
            print("-- 后缀来自 contentops/buyershow.py 的 _run_jimeng_post()：")
            print("   Realistic casual snapshot of this exact product. <style_hint>. "
                  "Look: <LOOKS 之一>. Not a studio render, no text overlay, no watermark.")
            print("   画面中不要出现任何文字、字母、品牌字样、logo、价格、折扣标签、促销贴纸、"
                  "横幅、水印、二维码；参考图里的促销信息一律不要画进结果，只还原商品本身的"
                  "款式、颜色、面料和工艺细节。")

    print("=" * 100)
    print(f"共打印 {len(posts)} 篇，其中 {stored} 篇有落库的完整 prompt。"
          "新跑一批后就能逐字对照。")


if __name__ == "__main__":
    main()
