"""按商品汇总集团店搜推素材明细。"""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from .flywheel_inputs import _csv_text


REPORT_DIR = Path(r"E:\09-集团店\04-运营\09-搜索坑位")
GROUPS = {
    "全量": ("全量",),
    "高价值": ("高价值", "搜推高价值"),
    "优选": ("优选", "店铺优选"),
    "重点": ("重点",),
}
WINDOWS = ("1", "7", "30")
TRAFFIC_FIELDS = {
    "recommend_exposure": "猜你喜欢曝光人数",
    "search_exposure": "搜索曝光人数",
    "search_visitors": "搜索商品访客数",
    "recommend_visitors": "推荐商品访客数",
}
TRAFFIC_COLUMNS = [f"近{days}天{label}" for days in WINDOWS for label in TRAFFIC_FIELDS.values()]
LOGGER = logging.getLogger(__name__)


def _date_parts(value):
    if re.fullmatch(r"[0-9]{8}|[0-9]{4}[-_][0-9]{2}[-_][0-9]{2}", value):
        return _parse_date(value.replace("-", "").replace("_", ""))
    return None


def _parse_date(compact):
    try:
        return date(int(compact[:4]), int(compact[4:6]), int(compact[6:]))
    except ValueError:
        return None


def _files(root, today):
    by_day = {}
    for folder in root.iterdir():
        folder_day = _date_parts(folder.name)
        month_day = folder.name.replace("-", "").replace("_", "")
        short_date = bool(re.fullmatch(r"[0-9]{4}", month_day))
        if not (folder_day or short_date) or not folder.is_dir():
            continue
        for path in folder.iterdir():
            group = next((label for label, prefixes in GROUPS.items() if path.stem.startswith(prefixes)), None)
            suffix = path.suffix.lower()
            if not group or suffix not in (".xlsx", ".csv") or not path.is_file():
                continue
            stamp = re.search(r"(?<![0-9])([0-9]{8})(?![0-9])", path.stem)
            if stamp:
                report_day = _parse_date(stamp[1])
                if not report_day or (folder_day and report_day != folder_day):
                    continue
                if short_date and report_day.strftime("%m%d") != month_day:
                    continue
            else:
                report_day = folder_day or _parse_date(f"{today.year}{month_day}")
                if short_date and report_day and report_day > today:
                    report_day = _parse_date(f"{today.year - 1}{month_day}")
                if not report_day:
                    continue
            candidates = by_day.setdefault(report_day.isoformat(), {}).setdefault(group, [])
            candidates.append((bool(stamp), suffix == ".xlsx", path.stat().st_mtime_ns, path))
    return by_day


def _whole_number(value):
    text = str(value).strip().replace(",", "")
    if not re.fullmatch(r"[0-9]+(?:\.0+)?", text):
        raise ValueError("数值不是非负整数")
    return int(text.split(".")[0])


def _identifier(value):
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+(?:\.0+)?", text):
        raise ValueError("ID 格式无效，请保留完整数字")
    digits = text.split(".")[0]
    if isinstance(value, (int, float)) and len(digits) > 15:
        raise ValueError("Excel 数字格式可能丢失 ID 精度，请使用文本格式")
    return digits


def _headers(row):
    return [re.sub(r"\s+", "", str(value or "")).lower() for value in row]


def _slot_columns(headers):
    if len(headers) > 3 and headers[3] == "商品素材坑位":
        return (3,)
    # 较早的经营数据明细把 D 列的两个数字拆成独立列。
    if "当前坑位" in headers:
        for label in ("总坑位", "坑位数"):
            if label in headers:
                return headers.index("当前坑位"), headers.index(label)
    return ()


def _is_detail(headers):
    return ("商品id" in headers and bool(_slot_columns(headers))
            and all(column in headers for column in TRAFFIC_COLUMNS))


def _aggregate(rows, headers):
    product_column = headers.index("商品id")
    material_column = headers.index("素材id") if "素材id" in headers else None
    slot_columns = _slot_columns(headers)
    traffic_columns = [headers.index(column) for column in TRAFFIC_COLUMNS]
    slots = {}
    traffic_by_product = {}
    materials = {}
    for line, row in enumerate(rows, start=2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        try:
            product = _identifier(row[product_column])
            if len(slot_columns) == 1:
                parts = str(row[slot_columns[0]]).replace("／", "/").split("/")
            else:
                parts = [row[index] for index in slot_columns]
            if len(parts) != 2:
                raise ValueError("商品素材坑位应为已发篇数/坑位上限")
            used, capacity = (_whole_number(part) for part in parts)
            if slots.setdefault(product, (used, capacity)) != (used, capacity):
                raise ValueError("同一商品的坑位数据不一致")
            values = tuple(
                0 if row[index] is None or str(row[index]).strip() in ("", "-", "--", "—")
                else _whole_number(row[index]) for index in traffic_columns
            )
            material = row[material_column] if material_column is not None else None
            if material is not None and str(material).strip() not in ("", "-", "--", "—"):
                key = (product, _identifier(material))
                if key in materials:
                    if materials[key] != values:
                        raise ValueError("同一商品的同一素材有不同的曝光或访客数据")
                    continue
                materials[key] = values
        except (IndexError, ValueError) as exc:
            raise ValueError(f"第 {line} 行数据无效（{exc}）") from exc
        totals = traffic_by_product.setdefault(product, [0] * len(traffic_columns))
        for index, value in enumerate(values):
            totals[index] += value

    sums = [sum(totals[index] for totals in traffic_by_product.values()) for index in range(len(traffic_columns))]
    traffic = {}
    width = len(TRAFFIC_FIELDS)
    for index, days in enumerate(WINDOWS):
        data = dict(zip(TRAFFIC_FIELDS, sums[index * width:(index + 1) * width]))
        for kind in ("recommend", "search"):
            exposure = data[f"{kind}_exposure"]
            data[f"{kind}_rate"] = data[f"{kind}_visitors"] / exposure if exposure else None
        traffic[days] = data
    return {
        "product_count": len(slots),
        "total_slots": sum(capacity for _, capacity in slots.values()),
        "full_products": sum(used == capacity for used, capacity in slots.values()),
        "slot_demand": sum(used for used, _ in slots.values()),
        "traffic": traffic,
    }


def _read_detail(row_sets):
    for rows in row_sets:
        headers = _headers(next(rows, ()))
        if _is_detail(headers):
            return _aggregate(rows, headers)
    raise ValueError("找不到包含商品 ID、坑位及近 1／7／30 天曝光访客的素材明细")


@lru_cache(maxsize=32)
def _read_report(path, modified_at, size):
    if path.suffix.lower() == ".csv":
        return _read_detail([csv.reader(io.StringIO(_csv_text(path)))])
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("读取 XLSX 需要 openpyxl") from exc
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        sheets = [workbook["明细数据"]] if "明细数据" in workbook else workbook.worksheets
        return _read_detail(sheet.values for sheet in sheets)
    finally:
        workbook.close()


def overview(root, today, requested_day=None):
    files = _files(root, today)
    dates = sorted(files, reverse=True)
    day = requested_day or (dates[0] if dates else None)
    if requested_day and requested_day not in files:
        raise LookupError("所选日期没有搜推素材报表")
    groups = []
    for group in GROUPS:
        result = {"label": group, "status": "missing", "message": "当日缺少报表"}
        candidates = files.get(day, {}).get(group, [])
        if candidates:
            _, _, _, path = max(candidates)
            try:
                stat = path.stat()
                summary = _read_report(path, stat.st_mtime_ns, stat.st_size)
                result = {"label": group, "status": "ok", **summary}
            except ValueError as exc:
                result = {"label": group, "status": "error", "message": str(exc)}
            except Exception:
                LOGGER.exception("搜推报表无法读取：%s", path.name)
                result = {"label": group, "status": "error", "message": "报表无法读取，请检查文件是否完整"}
        groups.append(result)
    return {"date": day, "dates": dates, "groups": groups}
