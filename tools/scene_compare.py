"""对比：dry-run 预期轴 vs 新批次实际落库的场景轴（只读，不生成、不花钱）。"""

import io
import json
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, r"E:\06-运营\小插件\内容管理看板")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner  # noqa: E402

RUN = sys.argv[1] if len(sys.argv) > 1 else "bs-1796348050-27e4c52e"
c = sqlite3.connect(r"E:\06-运营\小插件\内容管理看板\data\jobs.sqlite3")
c.row_factory = sqlite3.Row
run = dict(c.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (RUN,)).fetchone())
products = [str(r["product_id"]) for r in c.execute(
    "SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=? ORDER BY product_id", (RUN,))]
count = int(run["count"] or 4)
total = len(products) * count
title = ""
print(f"批次 {RUN}｜style={run['style']}｜{len(products)} 商品 × {count} 篇 = {total} 篇"
      f"｜created_at={run['created_at']}")

season = scene_planner.season_of("", when=run["created_at"])
expected = scene_planner.batch_axes(total, count=count, style=run["style"],
                                    season=season, seed=f"{RUN}|axes")
print(f"推断季节：{season}（dry-run 用同一个种子 {RUN}|axes）")

actual = []
for pid in products:
    row = c.execute("SELECT scenes FROM buyershow_items WHERE run_id=? AND product_id=?",
                    (RUN, pid)).fetchone()
    scenes = json.loads((row["scenes"] if row else "[]") or "[]")
    for index in range(count):
        scene = scenes[index] if len(scenes) > index else (scenes[-1] if scenes else {})
        actual.append((pid, index + 1, (scene or {}).get("axes") or {},
                       str(scene.get("en") or "")))

print(f"\n实际有场景的篇：{sum(1 for row in actual if row[2])} / {total}")


def stats(rows, keys):
    out = {}
    for key in keys:
        values = [row[key] for row in rows if row.get(key)]
        counter = Counter(values)
        out[key] = (len(counter), counter.most_common(1)[0][1] if counter else 0)
    return out


exp_rows = [{"location": row["location_zh"], "action": row["action_zh"],
             "light": row["light_zh"], "camera": row["camera_zh"]} for row in expected]
act_rows = [{"location": axes.get("location"), "action": axes.get("action"),
             "light": axes.get("light"), "camera": axes.get("camera")}
            for _pid, _idx, axes, _en in actual]

exp_stats = stats(exp_rows, ("location", "action", "light", "camera"))
act_stats = stats(act_rows, ("location", "action", "light", "camera"))
print("\n轴            dry-run 预期(种/最多重复)   实际(种/最多重复)")
for key, name in (("location", "地点"), ("action", "动作"), ("light", "光线"),
                  ("camera", "机位")):
    print(f"  {name:<6} {exp_stats[key][0]:>3} 种 / {exp_stats[key][1]:>2}×        "
          f"{act_stats[key][0]:>3} 种 / {act_stats[key][1]:>2}×")

exp_pairs = {(row["location"], row["action"]) for row in exp_rows}
act_pairs = {(row["location"], row["action"]) for row in act_rows if row["location"]}
print(f"\n(地点,动作) 唯一组合：预期 {len(exp_pairs)}/{total}｜实际 {len(act_pairs)}"
      f"/{sum(1 for r in act_rows if r['location'])}")

print("\n== 实际出现最多的地点 / 光线 / 动作")
for key, name in (("location", "地点"), ("light", "光线"), ("action", "动作")):
    counter = Counter(row[key] for row in act_rows if row[key])
    print(f"  {name}: {counter.most_common(6)}")

print("\n== 逐篇对照（前 8 篇）：预期 brief vs 实际场景句")
for index, ((pid, idx, axes, en), exp) in enumerate(zip(actual, expected)):
    if index >= 8:
        break
    print(f"\n  #{index + 1} 商品 {pid} p{idx}")
    print(f"    预期地点/动作/光线: {exp['location_zh']} / {exp['action_zh']} / {exp['light_zh']}")
    print(f"    实际 axes        : {axes.get('location')} / {axes.get('action')} / {axes.get('light')}")
    print(f"    实际场景句        : {en[:110]}")


# ---------------------------------------------------------------- 句子是否照 brief 走
# 素材大师返回的 `axes` 是它自己填的通用值（跟句子对不上），所以要看**句子本身**有没有落实我们的轴。
PREPS = ("in front of ", "at the entrance of ", "outside ", "inside ", "beside ", "near ",
         "along ", "across ", "over ", "on the ", "on a ", "on an ", "on ", "in the ", "in a ",
         "in an ", "in ", "at the ", "at a ", "at ", "by the ", "by a ", "by ")


def stem(text: str) -> str:
    value = str(text or "").lower().strip()
    for prep in PREPS:
        if value.startswith(prep):
            return value[len(prep):].strip()
    return value


def hit(sentence: str, phrase: str) -> bool:
    needle = stem(phrase)
    if len(needle) < 4:
        return False
    return needle in sentence.lower()


loc_hits = light_hits = 0
for (_pid, _idx, _axes, sentence), exp in zip(actual, expected):
    if not sentence:
        continue
    loc_hits += hit(sentence, exp["location_en"])
    light_hits += hit(sentence, exp["light_en"])
scored = sum(1 for row in actual if row[3])
print(f"\n== 场景句是否落实了中台的 brief（共 {scored} 篇有句子）")
print(f"  句子词面命中「要求的地点」: {loc_hits}/{scored}"
      "（素材大师会改写措辞，词面命中率天然偏低，只作粗看）")
print(f"  句子词面命中「要求的光线」: {light_hits}/{scored}")

# 季节是可以词面检查的：冬季 brief 一定带 winter 系词
WINTER_WORDS = ("winter", "cold", "chill", "snow", "fog", "frost", "dusk", "twilight",
                "bare", "scarf", "coat", "heating")
season_hits = 0
for _pid, _idx, _axes, sentence in actual:
    if sentence and any(word in sentence.lower() for word in WINTER_WORDS):
        season_hits += 1
print(f"  句子带「冬季/天色」标记: {season_hits}/{scored}"
      f"（这批推断季节 = {season}）")
