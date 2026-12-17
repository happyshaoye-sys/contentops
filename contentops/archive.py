"""出图归档：即梦产出的图在共享盘上再存一份。

目录规范（2026-12-04 按运营要求统一成「月 → 日期」两级）：
  生图中心：\\\\10.1.22.253\\图片视频\\图片\\货架\\模特\\百家好集团旗舰店\\Ai\\**内容素材**\\<月>月\\<MMDD>\\<款号>-<商品ID>\\
  买家秀  ：\\\\10.1.22.253\\图片视频\\图片\\货架\\模特\\百家好集团旗舰店\\Ai\\**AI买家秀**\\<月>月\\<MMDD>\\<款号>-<商品ID>\\
生图中心的图片文件名保持生成时的命名（新批次统一为 <商品ID>-p<篇号>-<序号>.jpg；
2026-12-03 之前的批次仍是 .png，要转换用 `python tools/buyershow_to_jpg.py --all`）。

设计约束：
- **绝不阻断出图**：共享盘不通、没权限、款号缺失，都只记日志，图仍在本地 data/output 里；
- 款号来自 `style_mappings`（先按店铺找，再回退默认店铺）；
- 根路径可用设置覆盖：生图中心 `buyershow_archive_root`、买家秀 `lab_archive_root`，
  设成空字符串即关闭归档。
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path

from . import db

SHARE_BASE = r"\\10.1.22.253\图片视频\图片\货架\模特\百家好集团旗舰店\Ai"
# 生图中心（原买家秀生产线）的图
DEFAULT_ROOT = SHARE_BASE + r"\内容素材"
# 新「买家秀」实验台的图，和内容素材分开放，避免和投放素材混在一起
LAB_DEFAULT_ROOT = SHARE_BASE + r"\AI买家秀"


def archive_root(connection) -> str:
    value = db.get_setting(connection, "buyershow_archive_root", DEFAULT_ROOT)
    return str(value if value is not None else DEFAULT_ROOT).strip()


def lab_archive_root(connection) -> str:
    value = db.get_setting(connection, "lab_archive_root", LAB_DEFAULT_ROOT)
    return str(value if value is not None else LAB_DEFAULT_ROOT).strip()


def style_code_for(connection, shop_id: str, product_id: str) -> str:
    """取款号：本店铺 → 默认店铺，都没有就空。"""
    for shop in (str(shop_id or ""), "local"):
        if not shop:
            continue
        row = connection.execute(
            "SELECT style_code FROM style_mappings WHERE shop_id=? AND product_id=?",
            (shop, str(product_id))).fetchone()
        if row and str(row["style_code"] or "").strip():
            return str(row["style_code"]).strip()
    return ""


def _recent_missing_alert(connection, product_id: str) -> bool:
    """24 小时内已经报过这个商品缺款号就不再重复报（每次归档都刷一条会淹掉告警列表）。"""
    cutoff = (datetime.now() - timedelta(hours=24)).isoformat(timespec="seconds")
    try:
        row = connection.execute(
            "SELECT 1 FROM alerts WHERE kind='style_code_missing' AND message LIKE ?"
            " AND created_at>=? LIMIT 1", (f"%{product_id}%", cutoff)).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        return True


def _warn_missing_style(connection, shop_id: str, product_id: str, channel: str, folder) -> None:
    """款号缺失时的显式告警。

    以前 `target_dir` 直接退化成纯商品 ID，目录建出来没人知道少了款号，
    等发到共享盘上看才发现（2026-12-06 运营发现 1100641886875 / 1101595318882 两个目录没有款号）。
    这里保证「缺款号」这件事在告警列表和执行日志里都留痕，并且给出补救入口。
    """
    db.log(connection, shop_id, channel, "出图归档 · 款号缺失", "警告",
           detail=f"product_id={product_id} 在 style_mappings 里没有款号，目录退化：{folder}"[:300])
    if _recent_missing_alert(connection, product_id):
        return
    try:
        db.alert(connection, "warning", "style_code_missing",
                 f"商品 {product_id} 没有款号：归档目录只有商品 ID、缺款号（{folder}）。"
                 f"先补款号（扩展 style_code_fetch / 素材中心），再跑 tools/archive_style_fix.py 改名",
                 shop_id=shop_id)
    except Exception:  # noqa: BLE001
        pass


def target_dir(root: str, style_code: str, product_id: str, when: datetime | None = None) -> Path:
    """<root>\\<月>月\\<MMDD>\\<款号>-<商品ID>（运营口径：月份-日期两级）。"""
    moment = when or datetime.now()
    folder = f"{style_code}-{product_id}" if style_code else str(product_id)
    return (Path(root) / f"{moment.month}月" / moment.strftime("%m%d") / folder)


def archive_images(connection, *, shop_id: str, product_id: str, paths, run_id: str = "",
                   when: datetime | None = None) -> dict:
    """把图片复制到共享盘。返回 {ok, dir, copied, missing, error}，永不抛异常。"""
    result = {"ok": False, "dir": "", "copied": 0, "missing": 0, "error": ""}
    root = archive_root(connection)
    if not root:
        result["error"] = "归档已关闭（buyershow_archive_root 为空）"
        return result
    files = [Path(path) for path in (paths or [])]
    files = [path for path in files if path.is_file()]
    if not files:
        result["error"] = "没有可归档的本地文件"
        return result
    style_code = style_code_for(connection, shop_id, product_id)
    folder = target_dir(root, style_code, product_id, when)
    if not style_code:
        _warn_missing_style(connection, shop_id, product_id, "rpa", folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        result["error"] = f"建目录失败：{error}"
        db.log(connection, shop_id, "rpa", "买家秀 · 出图归档", "失败",
               detail=f"{folder}｜{result['error']}"[:300])
        return result
    copied = 0
    missing = 0
    for path in files:
        try:
            shutil.copy2(path, folder / path.name)
            copied += 1
        except OSError:
            missing += 1
    result.update(ok=copied > 0, dir=str(folder), copied=copied, missing=missing,
                  style_code=style_code)
    db.log(connection, shop_id, "rpa", "买家秀 · 出图归档",
           "成功" if copied else "失败",
           detail=f"{copied} 张 → {folder}"[:300] + (f"｜{missing} 张失败" if missing else ""))
    return result


def archive_lab_images(connection, *, shop_id: str, product_id: str, paths, strategy: str = "",
                       when: datetime | None = None) -> dict:
    """生图实验台的图归档到 AI买家秀\\<月>月\\<MMDD>\\<款号>-<商品ID>\\。

    文件名为 <款号>-<商品ID>-<策略>-<原始文件名>，缺款号时以商品 ID 开头。
    和其它归档一样：出错只记日志，绝不抛异常、绝不阻断出图。
    """
    result = {"ok": False, "dir": "", "copied": 0, "missing": 0, "error": ""}
    root = lab_archive_root(connection)
    if not root:
        result["error"] = "归档已关闭（lab_archive_root 为空）"
        return result
    files = [Path(path) for path in (paths or [])]
    files = [path for path in files if path.is_file()]
    if not files:
        result["error"] = "没有可归档的本地文件"
        return result
    style_code = style_code_for(connection, shop_id, product_id)
    folder = target_dir(root, style_code, product_id, when)
    if not style_code:
        _warn_missing_style(connection, shop_id, product_id, "lab", folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        result["error"] = f"建目录失败：{error}"
        db.log(connection, shop_id, "lab", "买家秀 · 出图归档", "失败",
               detail=f"{folder}｜{result['error']}"[:300])
        return result
    copied = 0
    missing = 0
    prefix = f"{folder.name}-{strategy}" if strategy else folder.name
    for path in files:
        name = f"{prefix}-{path.name}"
        try:
            shutil.copy2(path, folder / name)
            copied += 1
        except OSError:
            missing += 1
    result.update(ok=copied > 0, dir=str(folder), copied=copied, missing=missing,
                  style_code=style_code)
    db.log(connection, shop_id, "lab", "买家秀 · 出图归档",
           "成功" if copied else "失败",
           detail=f"{copied} 张 → {folder}"[:300] + (f"｜{missing} 张失败" if missing else ""))
    return result


def archive_run(connection, run_id: str) -> dict:
    """把某一批已出图的篇全部归档一次（补归档用），并把路径写回 buyershow_posts.archive_dir。"""
    rows = connection.execute(
        "SELECT p.product_id, p.idx, p.image_keys, r.shop_id FROM buyershow_posts p"
        " JOIN buyershow_runs r ON r.run_id=p.run_id WHERE p.run_id=? AND p.status='generated'"
        " AND COALESCE(p.publish,'')<>'soutui_only'",
        (run_id,)).fetchall()
    root = Path(db.DATA).resolve().parent
    columns = {row[1] for row in connection.execute("PRAGMA table_info(buyershow_posts)")}
    if "archive_dir" not in columns:
        connection.execute("ALTER TABLE buyershow_posts ADD COLUMN archive_dir TEXT DEFAULT ''")
    summary = {"runs": 0, "copied": 0, "errors": []}
    for row in rows:
        try:
            keys = __import__("json").loads(row["image_keys"] or "[]")
        except ValueError:
            continue
        paths = []
        for key in keys:
            text = str(key or "")
            if text.startswith("local:"):
                candidate = (root / text.split(":", 1)[1]).resolve()
                if candidate.is_file():
                    paths.append(candidate)
        if not paths:
            continue
        result = archive_images(connection, shop_id=str(row["shop_id"] or ""),
                                product_id=str(row["product_id"]), paths=paths, run_id=run_id)
        summary["runs"] += 1
        summary["copied"] += result.get("copied") or 0
        if result.get("error"):
            summary["errors"].append(f"{row['product_id']}：{result['error']}")
        elif result.get("dir"):
            connection.execute(
                "UPDATE buyershow_posts SET archive_dir=?, updated_at=? "
                "WHERE run_id=? AND product_id=? AND idx=?",
                (str(result["dir"]), db.now(), run_id, str(row["product_id"]), int(row["idx"])))
    return summary
