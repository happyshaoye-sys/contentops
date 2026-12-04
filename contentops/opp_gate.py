"""商机提报闸门（精简版）：只用「标题包含核心品类词 / 同义词」这一条规则。

为什么是这个口径（2026-12-03 复盘钉死的）：

- 平台 `related.item.list.query` **确实按商机返回不同数据**，我们的「商机 → 商品 ID」映射是对的；
- 但店里**没有对应在售商品**时（桶型牛仔裤、量感褶裥长裤、阔腿九分皮裤…），平台会回退成
  "店铺热门/兜底推荐"（桶型牛仔裤和羊毛马甲返回的是同一条 T 恤打头的列表）；
- 而默认设置 `opportunity_match_mode="platform"` 又写着"直接用、不二次过滤"，于是把这份兜底列表
  原样全量提交 —— 实测 1037 件里只有 424 件标题含商机核心品类词。

所以闸门只做两件事：
1. **标题必须包含商机的核心品类词**（同义词组内互认）——这就是平台报名要求里写的那条；
2. **跨商机重复断言**：两个不同品类的商机候选几乎完全相同（≥90%）→ 判定拿到了同一份兜底列表，整组跳过。

风格型商机（只有风格词、没有品类词）不在这里判，走人工/候选确认。
"""

from __future__ import annotations

from . import opp_match

# 同义词组（运营 2026-12-03 给的口径）
SYNONYM_GROUPS = [
    {"毛衫", "毛衣", "针织衫", "开衫", "羊毛衫"},
    {"外套", "大衣", "西装", "毛呢", "羽绒服"},
    {"t恤", "上衣", "内搭", "打底衫"},
]

DUPLICATE_THRESHOLD = 0.9
MIN_SET_SIZE = 5


def aliases_of(core: str) -> set[str]:
    """核心品类词 → 它所在的同义词组（没有同义词就它自己）。"""
    text = str(core or "").lower()
    for group in SYNONYM_GROUPS:
        if text in {word.lower() for word in group}:
            return set(group)
    return {str(core)} if core else set()


def judge(opportunity_name: str) -> dict:
    """商机 → {mode, core, aliases, note}。mode: category / material / style / invalid。"""
    parsed = opp_match.parse_opportunity(opportunity_name)
    mode = parsed.get("mode") or "style"
    core = str(parsed.get("core") or "")
    if mode == "material":
        # 只有材质词（灯芯绒复兴）：直接拿材质当"核心词"
        materials = parsed.get("materials") or []
        core = materials[0] if materials else ""
        aliases = set(materials)
    else:
        aliases = aliases_of(core)
    note = {"category": f"按核心品类词「{core}」校验",
            "material": f"按材质词「{core}」校验",
            "style": "风格型商机：没有品类词，标题校验不适用（走人工候选）",
            "invalid": "台账里这条不是商机（像是商品 ID）"}.get(mode, "")
    return {"mode": mode, "core": core, "aliases": aliases, "note": note}


def keep_items(opportunity_name: str, items: list[dict], *, title_key: str = "title") -> dict:
    """按标题保留能提报的商品。返回 {kept, dropped, reason}。"""
    verdict = judge(opportunity_name)
    products = [row for row in (items or []) if isinstance(row, dict) and str(row.get("id") or "")]
    if verdict["mode"] in ("style", "invalid") or not verdict["core"]:
        return {"kept": [], "dropped": len(products), "verdict": verdict,
                "reason": verdict["note"] or "没有可校验的核心词"}
    aliases = {word.lower() for word in verdict["aliases"]}
    kept, dropped_titles = [], []
    for product in products:
        title = str(product.get(title_key) or "").lower()
        if any(word in title for word in aliases):
            kept.append(product)
        else:
            dropped_titles.append(str(product.get(title_key) or "")[:40])
    reason = (f"标题含「{'/'.join(sorted(verdict['aliases']))}」{len(kept)} 件，"
              f"标题不含的 {len(dropped_titles)} 件被拦下")
    return {"kept": kept, "dropped": len(dropped_titles), "verdict": verdict,
            "dropped_titles": dropped_titles[:5], "reason": reason}


def cross_duplicates(item_sets: dict, names: dict, threshold: float = DUPLICATE_THRESHOLD) -> list:
    """找出「不同品类的商机却拿到几乎同一批商品」的对，返回 [(keyA, keyB, 重叠率, 共同数)]。"""
    keys = [key for key, value in item_sets.items() if value]
    found = []
    for index in range(len(keys)):
        for other in range(index + 1, len(keys)):
            left, right = item_sets[keys[index]], item_sets[keys[other]]
            small = min(len(left), len(right))
            if small < MIN_SET_SIZE:
                continue
            common = len(left & right)
            if common / small < threshold:
                continue
            left_words = judge(names.get(keys[index], ""))["aliases"]
            right_words = judge(names.get(keys[other], ""))["aliases"]
            if {word.lower() for word in left_words} & {word.lower() for word in right_words}:
                continue  # 同类同义词组（针织衫家族）共用一批是正常的
            found.append((keys[index], keys[other], round(common / small, 2), common))
    return found
