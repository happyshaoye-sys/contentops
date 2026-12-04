"""开批前dry-run：不花钱，先把这批 20×4 篇的场景轴和中文 brief 打出来看多样性。

用法：
  python tools/scene_dryrun.py                          # 默认 20 商品 × 4 篇、model、按当天日期定季节
  python tools/scene_dryrun.py --products 10 --count 4 --style product --title "韩版V领卫衣女秋冬"
  python tools/scene_dryrun.py --run bs-1796290596-4d263c8f   # 用真实批次里的商品和风格

输出：每个轴的取值数 / 最大重复次数 / (地点,动作) 唯一组合数，以及前 N 条 brief。
"""

import argparse
import io
import json
import sys
from collections import Counter

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, scene_planner  # noqa: E402

TITLE = "Basic House/百家好韩版V领卫衣女秋冬宽松显瘦套头衫"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--products", type=int, default=20)
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--style", default="model", choices=("model", "product"))
    parser.add_argument("--title", default=TITLE)
    parser.add_argument("--run", default="")
    parser.add_argument("--show", type=int, default=12, help="打印前几条 brief")
    parser.add_argument("--seed", default="dryrun")
    args = parser.parse_args()

    if args.run:
        with db.connect() as connection:
            run = connection.execute("SELECT style, count, created_at FROM buyershow_runs"
                                     " WHERE run_id=?", (args.run,)).fetchone()
            products = [row["product_id"] for row in connection.execute(
                "SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=?", (args.run,))]
        if run is None or not products:
            raise SystemExit(f"批次 {args.run} 不存在或没有商品")
        style, count, when = run["style"], int(run["count"]), run["created_at"]
        products_count = len(products)
    else:
        style, count, when, products_count = args.style, args.count, None, args.products

    profile = scene_planner.profile_from_title(args.title)
    season = scene_planner.season_of(args.title, when=when)
    total = products_count * count
    axes = scene_planner.batch_axes(total, count=count, style=style, season=season,
                                    seed=f"{args.seed}|axes")
    print(f"style={style}｜{products_count} 商品 × {count} 篇 = {total} 篇｜季节={season}")
    for key, name in (("location_zh", "地点"), ("action_zh", "动作"), ("light_zh", "光线"),
                      ("camera_zh", "机位")):
        counter = Counter(row[key] for row in axes)
        print(f"  {name}: {len(counter)} 种 / 最大重复 {counter.most_common(1)[0][1]}×")
    if style == "model":
        counter = Counter(row["person"][4] for row in axes if row.get("person"))
        print(f"  人物: {len(counter)} 种 / 最大重复 {counter.most_common(1)[0][1]}×")
    pairs = Counter((row["location_zh"], row["action_zh"]) for row in axes)
    print(f"  (地点,动作) 唯一组合: {len(pairs)}/{total}")
    print(f"  机位远近: {dict(Counter(row['shot'] for row in axes))}")

    print("\n== 前几条 brief（素材大师收到的 prompts）")
    for index, row in enumerate(axes[:args.show], 1):
        print(f"  {index:>2}. {scene_planner.brief(row, profile, style=style)}")

    print("\n== 商品 0 的 4 条场景句（本地规划器口径）")
    plan = scene_planner.plan(profile, count, style=style, prompts=(), seed=args.seed,
                              axes=axes[:count])
    for scene in plan["scenes"]:
        print("  -", scene["en"][:150])


if __name__ == "__main__":
    main()
