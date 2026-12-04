"""图像相似度自检：拿真实的商机图样 × 商品主图跑一遍，看分数有没有区分度。

数据来源（都不需要开浏览器）：
  - 商机图样：`submissions.detail.cover`（「读取清单」时从 mtop `tfPics` 存下来的）
  - 商品主图：`assets.reference` / `materials` 里的主图（本地或 alicdn URL 都能读）

用法：
    python tools/opp_image_preflight.py                # 挑有 cover 的商机各比 5 张
    python tools/opp_image_preflight.py --limit 3      # 只跑 3 个商机
    python tools/opp_image_preflight.py --save         # 相似度写进 checks 表
"""

import io
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import image_match  # noqa: E402


def product_images(connection, limit=200):
    """商品 → 主图：先 assets 里的 http 直链，再补本地素材库（browser-materials）里的主图。"""
    rows = []
    seen = set()
    try:
        for row in connection.execute(
                "SELECT product_id, reference FROM assets WHERE reference LIKE 'http%'"
                " AND (asset_type LIKE '%主图%' OR asset_type LIKE '%商品%')"
                " ORDER BY created_at DESC LIMIT ?", (limit * 4,)):
            product_id = str(row["product_id"])
            if product_id in seen:
                continue
            seen.add(product_id)
            rows.append({"id": product_id, "image": str(row["reference"]), "title": ""})
            if len(rows) >= limit:
                break
    except sqlite3.Error:
        pass
    return rows


def local_materials_images(connection, titles, limit=120):
    """素材库里的主图（本地文件路径也能被 image_match 读）。"""
    import workflow as flow

    out = []
    for product_id in list(titles.keys())[:limit]:
        if not str(product_id).isdigit():
            continue
        for shop in ("basichouse_jituan", "local"):
            materials = flow.load_browser_materials(str(product_id), shop)
            images = materials.get("images") or []
            if images:
                out.append({"id": str(product_id), "image": str(images[0]),
                            "title": titles.get(str(product_id), "")})
                break
    return out


def main():
    limit = 0
    save = "--save" in sys.argv
    for index, item in enumerate(sys.argv):
        if item == "--limit" and index + 1 < len(sys.argv):
            limit = int(sys.argv[index + 1])
    connection = sqlite3.connect(ROOT / "data" / "jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    submissions = connection.execute(
        "SELECT submission_id, target_key, detail, matched_items FROM submissions"
        " ORDER BY updated_at DESC LIMIT 200").fetchall()
    with_cover = []
    for row in submissions:
        try:
            detail = json.loads(row["detail"] or "{}")
        except ValueError:
            continue
        cover = str(detail.get("cover") or "")
        if cover.startswith("http"):
            with_cover.append((row["submission_id"], str(row["target_key"]), cover, detail))
    print(f"台账里带「商机图样」的商机：{len(with_cover)} 个")
    if not with_cover:
        print("还没有 cover —— 需要重新点一次「接口读取清单」（扩展 3.78.0 起会把 tfPics 存进台账）")
        return 1
    images = product_images(connection)
    # 标题：优先用历史配对过的商品标题，其次 tasks 里的商品标题
    titles = {}
    for row in submissions:
        try:
            items = json.loads(row["matched_items"] or "[]")
        except ValueError:
            continue
        for item in items:
            if isinstance(item, dict) and str(item.get("id") or "").isdigit():
                titles[str(item["id"])] = str(item.get("title") or "")
    try:
        for row in connection.execute(
                "SELECT product_id, title FROM tasks WHERE title IS NOT NULL AND title != ''"
                " ORDER BY created_at DESC LIMIT 500"):
            titles.setdefault(str(row["product_id"]), str(row["title"]))
    except sqlite3.Error:
        pass
    for product in images:
        product["title"] = titles.get(product["id"], "") or product["id"]
    known = {row["id"] for row in images}
    extra = [row for row in local_materials_images(connection, titles) if row["id"] not in known]
    images.extend(extra)
    print(f"可比对的商品主图：{len(images)} 张")
    if limit:
        with_cover = with_cover[:limit]
    lines, saved = [], 0
    for submission_id, key, cover, detail in with_cover:
        ranked = image_match.rank_by_image(cover, images, limit=5)
        lines.append(f"商机「{key}」图样 {cover[:60]}…")
        if str(detail.get("desc") or ""):
            lines.append(f"   解读：{str(detail['desc'])[:100]}")
        for product in ranked:
            flag = "✅" if product["same_style"] else "  "
            lines.append(f"   {flag} {product['score']:.3f}（色 {product['color']:.2f}/"
                         f"构 {product['shape']:.2f}）{product['id']} {product['title'][:34]}")
            if save:
                connection.execute(
                    "INSERT INTO checks (check_id, asset_id, task_id, kind, similarity_score,"
                    " threshold, check_result, compared_with, detail, created_at)"
                    " VALUES (?, '', '', 'opportunity_style', ?, 0.62, ?, ?, ?, datetime('now'))",
                    (f"{submission_id[:8]}-{product['id']}", product["score"],
                     "pass" if product["same_style"] else "fail", cover[:200],
                     json.dumps({"submission": submission_id, "key": key,
                                 "product": product["id"], "title": product["title"][:60],
                                 "color": product["color"], "shape": product["shape"]},
                                ensure_ascii=False)))
                saved += 1
        if not ranked:
            lines.append("   （图都取不到，跳过）")
    connection.commit()
    text = "\n".join(lines)
    print(text[:4000])
    (ROOT / "data" / "_opp_image_preflight.txt").write_text(text, encoding="utf-8")
    print()
    print(f"明细写到 data/_opp_image_preflight.txt" + (f"；checks 表写入 {saved} 条" if save else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
