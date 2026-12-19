# -*- coding: utf-8 -*-
"""款号 ↔ 商品 ID 的目录（聚水潭商品资料 + 生意参谋商品表）。

为什么要它（2026-12-19 运营反馈「视频里一半款号匹配不到商品」）：
    视频文件名里是**款号**，要落到商品 ID 才能发。以前 `style_mappings` 只有 341 条，
    全靠扩展逐个商品去详情页捞「商家编码」，覆盖不到视频里出现的款号（198 个视频里 108 个匹配不上）。

数据源（用户 2026-12-19 指的路，实测确认）：
    · 款号↔商品 ID：`\\\\10.1.22.253\\天猫mark\\mark0706啊\\聚水潭\\店铺商品资料_聚水潭映射.csv`
        列：`平台店铺款式编码`(= 淘宝商品 ID)、`线上款式编码`(= 款号)、`店铺名称`、`商品名称`
        注意：用户给的 `聚水潭\\库存快照\\2026-12` 里的**日库存快照没有商品 ID**
        （只有 sku_id / i_id / 品类 / 库存），真正的映射是上一级这份 `店铺商品资料_聚水潭映射.csv`。
    · 商品 ID ↔ 商品名称：`\\\\10.1.22.253\\天猫mark\\2026\\集团店\\生意参谋\\商品\\<日期>\\商品-整体-<日期>.xlsx`
        列：商品 ID、商品名称、支付金额……（一天一个文件，取最新的那份）

口径：只取店铺名含「集团」的行（本店 `basichouse_jituan` = 百家好集团旗舰店）。
    一个款号对多个商品 ID 是常态（同一款开了多个链接），选哪个商品交给调用方按 7 日 GMV 决定。
"""

from __future__ import annotations

import csv
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import const, db

CHINA_TZ = timezone(timedelta(hours=8))
JST_MAPPING = Path(r"\\10.1.22.253\天猫mark\mark0706啊\聚水潭\店铺商品资料_聚水潭映射.csv")
SYCM_FOLDER = Path(r"\\10.1.22.253\天猫mark\2026\集团店\生意参谋\商品")
DEFAULT_SHOP_KEYWORD = "集团"
FRESH_HOURS = 12
JST_COLUMNS = ("平台店铺款式编码", "线上款式编码", "店铺名称", "商品名称")
SYCM_PATTERN = re.compile(r"^商品-整体-(\d{4}-\d{2}-\d{2})\.xlsx$")
PRODUCT_ID = re.compile(r"^[0-9]{6,20}$")


class StyleCatalogError(ValueError):
    """文件读不到 / 结构不对。"""


# ---------------------------------------------------------------- 表
def ensure_tables(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS product_titles (
            product_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT ''
        )
    """)


# ---------------------------------------------------------------- 读文件
def _jst_path(connection):
    value = str(db.get_setting(connection, "style_catalog_jst_file", "") or "").strip()
    return Path(value) if value else JST_MAPPING


def _sycm_folder(connection):
    value = str(db.get_setting(connection, "style_catalog_sycm_dir", "") or "").strip()
    return Path(value) if value else SYCM_FOLDER


def _shop_keyword(connection):
    value = str(db.get_setting(connection, "style_catalog_shop_keyword", "") or "").strip()
    return value or DEFAULT_SHOP_KEYWORD


def read_jst(path, shop_keyword=DEFAULT_SHOP_KEYWORD):
    """读聚水潭商品资料 → ({款号: {商品 ID}}, {商品 ID: 商品名称})。"""
    folder = Path(str(path))
    if not folder.is_file():
        raise StyleCatalogError(f"聚水潭商品资料读不到：{str(path)[:80]}")
    pairs, titles = {}, {}
    with folder.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [name for name in JST_COLUMNS if name not in (reader.fieldnames or [])]
        if missing:
            raise StyleCatalogError(f"聚水潭商品资料缺少列：{'、'.join(missing)}")
        for row in reader:
            shop_name = str(row.get("店铺名称") or "")
            if shop_keyword and shop_keyword not in shop_name:
                continue
            product_id = str(row.get("平台店铺款式编码") or "").strip()
            code = str(row.get("线上款式编码") or "").strip().upper()
            if not PRODUCT_ID.match(product_id):
                continue
            title = str(row.get("商品名称") or "").strip()
            if title:
                titles.setdefault(product_id, title)
            if code:
                pairs.setdefault(code, set()).add(product_id)
    return pairs, titles


def _xlsx_rows(path):
    """极简 xlsx 读取：第一行表头，其余行按列序返回（共享字符串 + 内联字符串都认）。"""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            xml = archive.read("xl/sharedStrings.xml").decode("utf-8", errors="replace")
            shared = [re.sub(r"<[^>]+>", "", item)
                      for item in re.findall(r"<si>(.*?)</si>", xml, re.S)]
        sheet = next((name for name in names if name.startswith("xl/worksheets/sheet")), "")
        if not sheet:
            return []
        xml = archive.read(sheet).decode("utf-8", errors="replace")
    rows = []
    for row_xml in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
        values = []
        for _ref, kind, body in re.findall(
                r'<c[^>]*?r="([A-Z]+\d+)"([^>]*)>(.*?)</c>', row_xml, re.S):
            text = re.sub(r"<[^>]+>", "", body)
            if 't="s"' in _ref + kind and text.isdigit():
                index = int(text)
                text = shared[index] if index < len(shared) else ""
            values.append(text)
        rows.append(values)
    return rows


def latest_sycm(connection):
    """生意参谋「商品-整体」最新一天的文件（没有就返回 None, ""）。

    目录结构实测：`…\\生意参谋\\商品\\<YYYY-MM-DD>\\商品-整体-<YYYY-MM-DD>.xlsx`
    （也兼容直接放在 `商品\\` 下面）。
    """
    folder = _sycm_folder(connection)
    if not folder.is_dir():
        return None, ""
    newest = None
    candidates = []
    for child in folder.iterdir():
        if child.is_dir():
            candidates.extend(child.glob("商品-整体-*.xlsx"))
        elif child.is_file():
            candidates.append(child)
    for child in candidates:
        match = SYCM_PATTERN.match(child.name)
        if match:
            if newest is None or match.group(1) > newest[0]:
                newest = (match.group(1), child)
    if newest is None:
        return None, ""
    return newest[1], newest[0]


def read_sycm(path):
    """读生意参谋商品-整体 → ({商品 ID: 商品名称}, {商品 ID: 支付金额}, 统计日期)。"""
    file = Path(str(path))
    if not file.is_file():
        raise StyleCatalogError(f"生意参谋商品表读不到：{str(path)[:80]}")
    rows = _xlsx_rows(file)
    if not rows:
        raise StyleCatalogError("生意参谋商品表是空的")
    header = [str(name).strip() for name in rows[0]]
    try:
        id_index = header.index("商品ID")
        name_index = header.index("商品名称")
    except ValueError as error:
        raise StyleCatalogError("生意参谋商品表缺少「商品ID」或「商品名称」列") from error
    gmv_index = header.index("支付金额") if "支付金额" in header else -1
    day_index = header.index("统计日期") if "统计日期" in header else -1
    titles, gmv, day = {}, {}, ""
    for row in rows[1:]:
        if len(row) <= max(id_index, name_index):
            continue
        product_id = str(row[id_index]).strip().lstrip("'")
        if not PRODUCT_ID.match(product_id):
            continue
        name = str(row[name_index]).strip()
        if name:
            titles[product_id] = name
        if gmv_index >= 0 and len(row) > gmv_index:
            try:
                gmv[product_id] = float(str(row[gmv_index]).replace(",", "") or 0)
            except ValueError:
                pass
        if day_index >= 0 and not day and len(row) > day_index:
            day = str(row[day_index]).strip()
    return titles, gmv, day


# ---------------------------------------------------------------- 落库
def _store_titles(connection, titles, source):
    stamp = db.now()
    rows = [(product_id, title[:200], source, stamp)
            for product_id, title in titles.items() if product_id and title]
    connection.executemany(
        "INSERT INTO product_titles (product_id, title, source, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(product_id) DO UPDATE SET title=excluded.title, source=excluded.source,"
        " updated_at=excluded.updated_at", rows)
    return len(rows)


def sync(connection, shop=const.DEFAULT_SHOP, *, jst=None, sycm_dir=None, shop_keyword=None,
         force=False):
    """把聚水潭款号映射 + 生意参谋商品名称同步进库（幂等，可重复跑）。

    返回 {codes, products, titles, new_mappings, sycm_day, synced_at, skipped}。
    """
    ensure_tables(connection)
    keyword = shop_keyword or _shop_keyword(connection)
    path = Path(jst) if jst else _jst_path(connection)
    last = str(db.get_setting(connection, f"style_catalog_synced:{shop}", "") or "")
    if not force and last:
        try:
            stamp = datetime.fromisoformat(last)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - stamp < timedelta(hours=FRESH_HOURS) \
                    and path.is_file() and poll_jst(connection, path)[1] == str(db.get_setting(
                        connection, f"style_catalog_mtime:{shop}", "") or ""):
                return {"skipped": True, "synced_at": last, "codes": 0, "products": 0,
                        "titles": 0, "new_mappings": 0, "sycm_day": ""}
        except ValueError:
            pass
    pairs, titles = read_jst(path, keyword)
    known = {(row["product_id"], str(row["style_code"] or "").upper())
             for row in connection.execute("SELECT product_id, style_code FROM style_mappings")}
    stamp = db.now()
    rows = []
    for code, product_ids in pairs.items():
        for product_id in product_ids:
            rows.append((shop, product_id, code, stamp))
    connection.executemany(
        "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
        " VALUES (?, ?, ?, ?) ON CONFLICT(shop_id, product_id) DO UPDATE SET"
        " style_code=excluded.style_code, updated_at=excluded.updated_at", rows)
    new_count = sum(1 for shop_id, product_id, code, _ in rows
                    if (product_id, code) not in known)
    title_count = _store_titles(connection, titles, "jushuitan")
    sycm_day = ""
    sycm_titles, _gmv, sycm_day = {}, {}, ""
    try:
        sycm_path, _day = latest_sycm(connection)
        if sycm_path is not None:
            sycm_titles, _gmv, sycm_day = read_sycm(sycm_path)
            title_count += _store_titles(connection, sycm_titles, "sycm")
    except (StyleCatalogError, zipfile.BadZipFile, OSError):
        sycm_day = ""
    now_text = datetime.now(CHINA_TZ).isoformat(timespec="seconds")
    db.set_setting(connection, f"style_catalog_synced:{shop}", now_text)
    db.set_setting(connection, f"style_catalog_mtime:{shop}", poll_jst(connection, path)[1])
    db.log(connection, shop, "local", "款号目录 · 同步聚水潭/生意参谋", "完成",
           detail=(f"款号 {len(pairs)} 个 / 商品 {len({pid for ids in pairs.values() for pid in ids})} 个"
                   f" / 新增映射 {new_count} / 标题 {title_count}"
                   + (f" / 生意参谋 {sycm_day}" if sycm_day else "")))
    return {"skipped": False, "synced_at": now_text, "codes": len(pairs),
            "products": len({pid for ids in pairs.values() for pid in ids}),
            "titles": title_count, "new_mappings": new_count, "sycm_day": sycm_day}


def poll_jst(connection, path=None):
    """聚水潭商品资料文件的 (mtime 文本, 有没有变)。"""
    target = Path(path) if path else _jst_path(connection)
    try:
        return target.name, str(int(target.stat().st_mtime)) + ":" + str(target.stat().st_size)
    except OSError:
        return target.name, ""


def status(connection, shop=const.DEFAULT_SHOP):
    ensure_tables(connection)
    totals = connection.execute(
        "SELECT COUNT(*) AS n, COUNT(DISTINCT style_code) AS codes FROM style_mappings"
        " WHERE shop_id=?", (shop,)).fetchone()
    with_titles = connection.execute("SELECT COUNT(*) AS n FROM product_titles").fetchone()["n"]
    path = _jst_path(connection)
    sycm_path, sycm_day = latest_sycm(connection)
    return {
        "jst_file": str(path), "jst_ok": path.is_file(),
        "sycm_day": sycm_day, "sycm_ok": bool(sycm_path),
        "synced_at": str(db.get_setting(connection, f"style_catalog_synced:{shop}", "") or ""),
        "mappings": int(totals["n"]), "codes": int(totals["codes"]),
        "titles": int(with_titles),
    }


def title_of(connection, product_id):
    """商品 ID → 标题（聚水潭 / 生意参谋那份，素材库没采到时兜底用）。"""
    ensure_tables(connection)
    row = connection.execute("SELECT title FROM product_titles WHERE product_id=?",
                             (str(product_id or ""),)).fetchone()
    return str(row["title"] or "") if row is not None else ""
