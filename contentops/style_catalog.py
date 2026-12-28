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
import sqlite3
import time
import zipfile
from functools import lru_cache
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
    return _latest_in_folder(_sycm_folder(connection))


def _latest_in_folder(folder):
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
SYCM_GMV_DAYS = 14       # 生意参谋「商品-整体」按天补 GMV，只补最近这些天（一天一个文件）
SYCM_SCAN_TTL = 600      # 扫共享盘很慢（14 个目录 stat 要 2~3 秒）：目录清单在进程里缓存 10 分钟
_SYCM_SCAN = {"key": "", "at": 0.0, "files": {}}


def sycm_day_files(connection, days=SYCM_GMV_DAYS):
    """生意参谋「商品-整体」按天给出文件 → {日期: Path}（只要最近 days 天，同一天取最新的那份）。

    目录结构：`…\\生意参谋\\商品\\<YYYY-MM-DD>\\商品-整体-<YYYY-MM-DD>.xlsx`。
    注意同目录下还有一份 `商品_整体_<日期>_<日期>.xls`（原始导出的 3MB 大表，列名带下划线），
    这里只认 `商品-整体-<日期>.xlsx`（已经整理过、列名和 read_sycm 对得上的那份）。
    """
    folder = _sycm_folder(connection)
    key = f"{folder}|{int(days or 1)}"
    now = time.monotonic()
    if _SYCM_SCAN["key"] == key and now - _SYCM_SCAN["at"] < SYCM_SCAN_TTL:
        return dict(_SYCM_SCAN["files"])
    found = {}
    if not folder.is_dir():
        return {}
    for child in folder.iterdir():
        files = list(child.glob("商品-整体-*.xlsx")) if child.is_dir() else [child]
        for file in files:
            match = SYCM_PATTERN.match(file.name)
            if not match:
                continue
            try:
                stamp = (int(file.stat().st_mtime), file.name)
            except OSError:
                continue
            day = match.group(1)
            if day not in found or stamp > found[day][0]:
                found[day] = (stamp, file)
    ordered = sorted(found.items())[-max(1, int(days or 1)):]
    result = {day: file for day, (_, file) in ordered}
    _SYCM_SCAN.update({"key": key, "at": now, "files": dict(result)})
    return result


def _memory_db(connection):
    """内存库（单元测试）返回 True：用来避免默认去读网络共享盘。"""
    try:
        row = connection.execute("PRAGMA database_list").fetchone()
    except sqlite3.Error:
        return True
    return not str((row[2] if row is not None else "") or "").strip()


def sync_gmv(connection, shop, *, days=SYCM_GMV_DAYS, force=False):
    """把生意参谋「商品-整体」的「支付金额」写进 flywheel_gmv（图文飞轮的 GMV 来源之一）。

    2026-12-21：原来 read_sycm 只把「商品名称」落库，支付金额读到就丢了 —— 所以 12-18/12-19 的
    生意参谋文件早就在共享盘上，图文飞轮里 GMV 却还停在 12-17，只能手工传。
    现在一天一个文件自动补进来：同一天如果已经有一份**更新的**手工上传（updated_at 比文件还新），
    就不覆盖它；手工传的文件仍然优先。
    """
    files = sycm_day_files(connection, days)
    if files and _sycm_folder(connection) == SYCM_FOLDER and _memory_db(connection):
        # 没显式设过目录 + 内存库（测试）：别去碰网络共享盘——读 14 个 xlsx 要十秒，
        # 还会把真实 GMV 灌进测试库把用例弄脏。真库（文件库）照常读。
        files = {}
    if not files:
        return {"days": 0, "rows": 0, "latest": "", "skipped": True}
    signature = ";".join(
        f"{day}:{int(file.stat().st_mtime)}:{file.stat().st_size}" for day, file in files.items())
    key = f"style_catalog_gmv:{shop}"
    if not force and str(db.get_setting(connection, key, "") or "") == signature:
        return {"days": 0, "rows": 0, "latest": max(files), "skipped": True}
    stored_days = 0
    rows = 0
    kept = []
    for day, file in files.items():
        # 先看库里这一天有没有更新的数据：有就直接跳过，**不要先把 xlsx 读出来**
        # （读一个 3300 行的 xlsx 在共享盘上要 1~3 秒，14 个文件就是十几秒）。
        try:
            file_time = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat(
                timespec="seconds")
        except OSError:
            continue
        existing = connection.execute(
            "SELECT MAX(updated_at) FROM flywheel_gmv WHERE shop_id=? AND day=?",
            (shop, day)).fetchone()[0]
        if existing and str(existing) > file_time:
            kept.append(day)
            continue
        try:
            _titles, gmv, inside_day = read_sycm(file)
        except (StyleCatalogError, zipfile.BadZipFile, OSError, ValueError):
            continue
        target = inside_day or day
        if not gmv:
            continue
        stamp = db.now()
        connection.execute("DELETE FROM flywheel_gmv WHERE shop_id=? AND day=?", (shop, target))
        connection.executemany(
            "INSERT INTO flywheel_gmv (shop_id,day,product_id,gmv,updated_at) VALUES (?,?,?,?,?)",
            [(shop, target, product_id, str(amount), stamp) for product_id, amount in gmv.items()])
        connection.commit()          # 一天一个事务：别把写锁攥十几秒，别的页面还要读库
        stored_days += 1
        rows += len(gmv)
    db.set_setting(connection, key, signature)
    if stored_days:
        db.log(connection, shop, "local", "图文飞轮 · 生意参谋 GMV", "完成",
               detail=f"补了 {stored_days} 天 / {rows} 行，最新 {max(files)}"
                      + (f"；手工传过更新的 {kept} 天没覆盖" if kept else ""))
    return {"days": stored_days, "rows": rows, "latest": max(files), "skipped": False,
            "kept": kept}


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
    # 生意参谋「商品-整体」里的支付金额顺手补进图文飞轮的 GMV（一天一个文件，原来读到就丢了）
    gmv_result = {"days": 0, "rows": 0, "latest": "", "skipped": True}
    try:
        gmv_result = sync_gmv(connection, shop)
    except (StyleCatalogError, zipfile.BadZipFile, OSError, ValueError, sqlite3.Error):
        gmv_result = {"days": 0, "rows": 0, "latest": "", "skipped": True}
    db.set_setting(connection, f"style_catalog_synced:{shop}", now_text)
    db.set_setting(connection, f"style_catalog_mtime:{shop}", poll_jst(connection, path)[1])
    db.log(connection, shop, "local", "款号目录 · 同步聚水潭/生意参谋", "完成",
           detail=(f"款号 {len(pairs)} 个 / 商品 {len({pid for ids in pairs.values() for pid in ids})} 个"
                   f" / 新增映射 {new_count} / 标题 {title_count}"
                   + (f" / 生意参谋 {sycm_day}" if sycm_day else "")
                   + (f" / GMV 补 {gmv_result['days']} 天 {gmv_result['rows']} 行"
                      if gmv_result.get("days") else "")))
    return {"skipped": False, "synced_at": now_text, "codes": len(pairs),
            "products": len({pid for ids in pairs.values() for pid in ids}),
            "titles": title_count, "new_mappings": new_count, "sycm_day": sycm_day,
            "gmv_days": gmv_result.get("days", 0), "gmv_rows": gmv_result.get("rows", 0),
            "gmv_latest": gmv_result.get("latest", "")}


def poll_jst(connection, path=None):
    """聚水潭商品资料文件的 (mtime 文本, 有没有变)。"""
    target = Path(path) if path else _jst_path(connection)
    try:
        return target.name, str(int(target.stat().st_mtime)) + ":" + str(target.stat().st_size)
    except OSError:
        return target.name, ""


@lru_cache(maxsize=8)
def _display_sycm(folder, minute):
    # 仅供视频飞轮的目录状态提示使用，实际同步仍实时读取。
    return _latest_in_folder(folder)


def status(connection, shop=const.DEFAULT_SHOP):
    ensure_tables(connection)
    totals = connection.execute(
        "SELECT COUNT(*) AS n, COUNT(DISTINCT style_code) AS codes FROM style_mappings"
        " WHERE shop_id=?", (shop,)).fetchone()
    with_titles = connection.execute("SELECT COUNT(*) AS n FROM product_titles").fetchone()["n"]
    path = _jst_path(connection)
    sycm_path, sycm_day = _display_sycm(_sycm_folder(connection), int(time.monotonic() // 60))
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
