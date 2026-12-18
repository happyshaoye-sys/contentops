"""Read daily product GMV and available 搜推 slots scoped to a shop."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path


_PRODUCT = ("product_id", "商品ID", "宝贝ID")
_GMV = ("gmv", "支付金额", "商品GMV")
_FREE = ("available_slots", "free_slots", "空余坑位", "剩余坑位", "可用坑位")
_USED = ("used_slots", "selfContentCount", "已用坑位", "已占用坑位")
_LIMIT = ("max_slots", "slot_limit", "maxSlotLimit", "坑位上限", "总坑位")
_DAY = ("date", "business_date", "统计日期", "日期")
_SHOP_ID = ("shop_id", "店铺ID")
_SHOP_NAME = ("shop_name", "店铺名称")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date().isoformat()
    return str(value).strip()


def _column(headers, aliases, *, required=False):
    names = {name.casefold() for name in aliases}
    matches = [index for index, name in enumerate(headers) if name in names]
    if len(matches) > 1:
        raise ValueError(f"列含义重复：{' / '.join(aliases)}")
    if not matches and required:
        raise ValueError(f"缺少列：{' / '.join(aliases)}")
    return matches[0] if matches else None


def _shop_key(value):
    return "".join(value.split()).casefold()


def _products(rows, kind, *, day=None, days=1, shop=None, shop_name=None, platform_shop_id=None):
    """Return (by_product, by_day)：GMV 按统计日拆开，坑位只有 by_product。"""
    headers = [_text(value).lstrip("\ufeff").casefold() for value in next(rows, ())]
    named_headers = [value for value in headers if value]
    if len(named_headers) != len(set(named_headers)):
        raise ValueError("表头存在重复列")
    product_column = _column(headers, _PRODUCT, required=True)
    date_column = _column(headers, _DAY)
    shop_column = _column(headers, _SHOP_ID)
    name_column = _column(headers, _SHOP_NAME)
    expected_shop_name = _shop_key(shop_name) if shop_name else None
    allowed_shops = {_text(value) for value in (shop, platform_shop_id) if value}
    window = max(1, int(days or 1))
    allowed_days = {(date.fromisoformat(day) - timedelta(days=offset)).isoformat()
                    for offset in range(window)} if day else set()
    stats_day = None
    if kind == "gmv":
        gmv_column = _column(headers, _GMV, required=True)
    else:
        free_column = _column(headers, _FREE)
        used_column = _column(headers, _USED)
        limit_column = _column(headers, _LIMIT)
        if (used_column is None) != (limit_column is None):
            raise ValueError("已用坑位和坑位上限需同时提供")
        if free_column is None and used_column is None:
            raise ValueError("缺少空余坑位，或已用坑位及坑位上限")

    result = {}
    by_day = {}
    seen_rows = set()
    for line, row in enumerate(rows, 2):
        values = [_text(value) for value in row]
        if not any(values):
            continue
        if len(values) != len(headers):
            raise ValueError(f"第 {line} 行列数与表头不符")
        product_id = values[product_column]
        if not re.fullmatch(r"[0-9]{6,20}", product_id) or int(product_id) == 0:
            raise ValueError(f"第 {line} 行商品 ID 无效")
        row_day = None
        if date_column is not None:
            row_day = values[date_column]
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row_day):
                raise ValueError(f"第 {line} 行统计日期必须是 YYYY-MM-DD")
            date.fromisoformat(row_day)
            if allowed_days and row_day not in allowed_days:
                raise ValueError(
                    f"第 {line} 行统计日期超出窗口：{min(allowed_days)} ~ {max(allowed_days)}")
            if kind == "slots":
                if stats_day is not None and row_day != stats_day:
                    raise ValueError(f"第 {line} 行统计日期与本文件其他行不一致")
                stats_day = row_day
        # 坑位一份文件里同一商品只能有一行；GMV 允许多天各一行（按窗口累计）
        identity = (row_day, product_id) if kind == "gmv" else product_id
        if identity in seen_rows:
            raise ValueError(f"第 {line} 行商品 ID 重复：{product_id}"
                             + (f"（{row_day}）" if kind == "gmv" and row_day else ""))
        seen_rows.add(identity)
        if shop_column is not None:
            row_shop = values[shop_column]
            if not row_shop or (allowed_shops and row_shop not in allowed_shops):
                raise ValueError(f"第 {line} 行店铺 ID 与本批不一致")
            if not allowed_shops:
                allowed_shops.add(row_shop)
        if name_column is not None:
            row_shop_name = _shop_key(values[name_column])
            if expected_shop_name is None:
                expected_shop_name = row_shop_name
            if not row_shop_name or row_shop_name != expected_shop_name:
                raise ValueError(f"第 {line} 行店铺名称与本批不一致")

        if kind == "gmv":
            amount = values[gmv_column]
            if not re.fullmatch(
                r"(?:[0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})(?:\.[0-9]{1,2})?", amount
            ):
                raise ValueError(f"第 {line} 行 GMV 无效")
            value = Decimal(amount.replace(",", ""))
            bucket = by_day.setdefault(row_day, {})
            bucket[product_id] = value
            result[product_id] = result.get(product_id, Decimal("0")) + value
        else:
            free = _slot_count(values[free_column], line) if free_column is not None else None
            if used_column is not None:
                used = _slot_count(values[used_column], line)
                limit = _slot_count(values[limit_column], line)
                if used > limit or (free is not None and free != limit - used):
                    raise ValueError(f"第 {line} 行坑位数量不一致")
                free = limit - used
            result[product_id] = free
    return result, by_day


def _slot_count(value, line):
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise ValueError(f"第 {line} 行坑位数必须是非负整数")
    return int(value)


def _read_csv(text, kind, **scope):
    try:
        return _products(csv.reader(io.StringIO(text, newline=""), strict=True), kind, **scope)
    except csv.Error as exc:
        raise ValueError(f"CSV 格式错误：{exc}") from exc


def read_gmv(text: str, *, day=None, days=1, shop=None, shop_name=None,
             platform_shop_id=None) -> dict[str, Decimal]:
    """Read product GMV from CSV; several 统计日期 inside the window are summed."""
    products, _ = _read_csv(text, "gmv", day=day, days=days, shop=shop, shop_name=shop_name,
                            platform_shop_id=platform_shop_id)
    return products


def read_gmv_document(text: str, *, day=None, days=1, shop=None, shop_name=None,
                      platform_shop_id=None) -> list[tuple[str | None, dict[str, Decimal]]]:
    """[(统计日期 or None, {商品ID: GMV})]；None = 文件没有日期列，落库时用业务日。"""
    _, by_day = _read_csv(text, "gmv", day=day, days=days, shop=shop, shop_name=shop_name,
                          platform_shop_id=platform_shop_id)
    return list(by_day.items())


def read_slots(text: str, *, day=None, shop=None, shop_name=None, platform_shop_id=None) -> dict[str, int]:
    """Read one row per product containing available_slots or used_slots and max_slots."""
    products, _ = _read_csv(text, "slots", day=day, shop=shop, shop_name=shop_name,
                            platform_shop_id=platform_shop_id)
    return products


def _csv_text(path):
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{path.name} 必须使用 UTF-8 或 GB18030 编码") from exc


def _workbook_gmv(path, **scope):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("读取 gmv.xlsx 需要 openpyxl，也可以另存为 gmv.csv") from exc
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"无法打开 {path.name}") from exc
    try:
        if "data" in workbook.sheetnames:
            sheet = workbook["data"]
        elif len(workbook.worksheets) == 1:
            sheet = workbook.worksheets[0]
        else:
            raise ValueError("GMV 工作簿需要 data 工作表或仅有一个工作表")
        return _products(sheet.values, "gmv", **scope)
    finally:
        workbook.close()


def read_gmv_file(path, *, day=None, days=1, shop=None, shop_name=None,
                  platform_shop_id=None) -> list[tuple[str | None, dict[str, Decimal]]]:
    """读磁盘上的 gmv.csv / gmv.xlsx（落地的每日文件）。"""
    path = Path(path)
    scope = {"day": day, "days": days, "shop": shop, "shop_name": shop_name,
             "platform_shop_id": platform_shop_id}
    if path.suffix.lower() == ".xlsx":
        return list(_workbook_gmv(path, **scope)[1].items())
    return read_gmv_document(_csv_text(path), **scope)


def read_slots_file(path, *, day=None, shop=None, shop_name=None, platform_shop_id=None):
    """读磁盘上的 slots.csv（手工上传的、或扩展回执写进来的坑位快照）。"""
    return read_slots(_csv_text(Path(path)), day=day, shop=shop, shop_name=shop_name,
                      platform_shop_id=platform_shop_id)


def daily_paths(root, shop, day):
    """root/shop/YYYY-MM-DD 下的 (gmv 文件, slots 文件) 路径；gmv 可为 csv 或 xlsx。"""
    if not isinstance(shop, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", shop):
        raise ValueError("店铺 ID 无效")
    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("日期必须是 YYYY-MM-DD")
    date.fromisoformat(day)
    directory = Path(root).resolve() / shop / day
    gmv_path = directory / "gmv.csv"
    if not gmv_path.exists() and (directory / "gmv.xlsx").exists():
        gmv_path = directory / "gmv.xlsx"
    return gmv_path, directory / "slots.csv"


def read_daily_inputs(
    root, shop, day, *, shop_name=None, platform_shop_id=None, days=1,
) -> tuple[list[tuple[str | None, dict[str, Decimal]]], dict[str, int]]:
    """Read gmv.csv (or gmv.xlsx) and slots.csv from root/shop/YYYY-MM-DD."""
    gmv_path, slot_path = daily_paths(root, shop, day)
    for path in (gmv_path, slot_path):
        if path.exists() and path.resolve() != path:
            raise ValueError(f"{path.name} 指向其他店铺、日期或输入文件")
    scope = {"day": day, "shop": shop, "shop_name": shop_name, "platform_shop_id": platform_shop_id}
    document = read_gmv_file(gmv_path, days=days, **scope)
    return document, read_slots_file(slot_path, **scope)

