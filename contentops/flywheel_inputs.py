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
_USED = ("used_slots", "selfContentCount", "已用坑位", "已占用坑位", "已占坑位")
_LIMIT = ("max_slots", "slot_limit", "maxSlotLimit", "坑位上限", "总坑位")
_DAY = ("date", "business_date", "统计日期", "日期")
_SLOT_DAY = (*_DAY, "采集日期（北京时间）")
_SHOP_ID = ("shop_id", "店铺ID")
_SHOP_NAME = ("shop_name", "店铺名称")
MATERIAL_CATEGORIES = ("搜推高价值", "店铺优选", "超级新品", "重点待新增精选素材")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, datetime) and value.time() == datetime.min.time():
        return value.date().isoformat()
    # Excel 里的数字/prod ID 常以浮点给出（100001.0），照原样 str 会变成 100001.0 过不了校验
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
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


def _products(rows, kind, *, day=None, days=1, shop=None, shop_name=None, platform_shop_id=None,
              allow_same_slots=False):
    """Return (by_product, by_day)：GMV 按统计日拆开，坑位只有 by_product。"""
    headers = []
    header_line = 0
    for header_line, row in enumerate(rows, start=1):
        headers = [_text(value).lstrip("\ufeff").casefold() for value in row]
        if any(headers):
            break
    named_headers = [value for value in headers if value]
    if len(named_headers) != len(set(named_headers)):
        raise ValueError("表头存在重复列")
    product_column = _column(headers, _PRODUCT, required=True)
    date_column = _column(headers, _DAY if kind == "gmv" else _SLOT_DAY)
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
    for line, row in enumerate(rows, start=header_line + 1):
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
        # 分类文件可能按标签重复商品，坑位须一致。GMV 可按统计日各有一行。
        identity = (row_day, product_id) if kind == "gmv" else product_id
        if identity in seen_rows and (kind == "gmv" or not allow_same_slots):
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
            if product_id in result and result[product_id] != free:
                raise ValueError(f"第 {line} 行商品 {product_id} 的坑位与前一条记录不一致")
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


def read_slots(text: str, *, day=None, shop=None, shop_name=None, platform_shop_id=None,
               allow_same_slots=False) -> dict[str, int]:
    """Read one row per product containing available_slots or used_slots and max_slots."""
    products, _ = _read_csv(text, "slots", day=day, shop=shop, shop_name=shop_name,
                            platform_shop_id=platform_shop_id, allow_same_slots=allow_same_slots)
    return products


# ---------------------------------------------------------------- 素材中心导出表（2026-12-22）
# 运营在素材中心按分类点「导出数据」拿到的是「高价值-搜推素材数据经营数据_20261222_xxx.csv」：
#   商品id, 商品名称, 商品类目, 商品素材坑位(0/9), 素材id, 素材标题, 素材类型, 近1天…（一长串指标）
# 一张表一个分类（文件名前缀写着「高价值」「店铺优选」…），同一个商品每个素材一行。
# 中台的分类快照表要的是「商品ID + 四个标签列(0/1) + 空余坑位」，所以手工把导出表传到
# 「商品分类 CSV（兜底）」会直接报「缺少列：搜推高价值」。这里补一个转换。
_EXPORT_PRODUCT = ("商品id", "商品ID", "商品 id", "商品编号", "itemId")
_EXPORT_SLOTS = ("商品素材坑位", "素材坑位", "坑位")
# 2026-12-23（运营实际导出的文件名）：
#   高价值-搜推素材数据经营数据_20261223_….xlsx  → 搜推高价值
#   优选-…    → 店铺优选
#   重点-…    → 重点待新增精选素材
#   全量-…    → 不打标签（condition={} 导的全店，只提供全店商品 + 坑位）
# 老导出（12-21 之前）文件名没有分类前缀，按「搜推高价值」处理（当初就是从高价值页导的）。
_EXPORT_TAG_PREFIX = (
    ("重点待新增", "重点待新增精选素材"),
    ("重点", "重点待新增精选素材"),
    ("高价值", "搜推高价值"),
    ("店铺优选", "店铺优选"),
    ("优选", "店铺优选"),
    ("超级新品", "超级新品"),
    ("全量", ""),
)
CATEGORY_HEADER = "商品ID," + ",".join(MATERIAL_CATEGORIES) + ",空余坑位"


def _export_tag(file_name):
    name = str(file_name or "")
    for prefix, tag in _EXPORT_TAG_PREFIX:
        if prefix in name:
            return tag
    return ""


def has_export_prefix(file_name):
    """文件名带没带分类前缀（高价值/优选/重点/全量…）。"""
    name = str(file_name or "")
    return any(prefix in name for prefix, _tag in _EXPORT_TAG_PREFIX)


def merge_material_exports(items, *, skipped=None):
    """把同一天的四张导出表合并成一份分类快照（2026-12-23 运营的口径）。

    高价值 290 ⊃ 重点 74；优选 47；全量 5000。合并规则：
      · 标签按文件名前缀打（全量那张不打）；
      · 同一个商品在几张表里出现 → 标签取并集；
      · 坑位必须一致（不一致就先别排，报出来核对）；
      · 商品以并集为准（全量那张把全店都带进来）；
      · 某张表**一个商品都没有**（例如当天没有「超级新品」）→ 跳过这张，不算错。
        2026-12-23 实测：4 KB 的超级新品表只有表头，原来这里直接抛错，
        整轮导出在落库阶段 500，任务卡在「执行中」——空表不能拖垮其它 4 张。

    skipped 传 list 时，把被跳过的表（文件名 + 原因）追加进去。
    """
    merged = {}
    for text, name in items:
        tag = _export_tag(name)
        try:
            converted = convert_material_export(text, file_name=name)
        except ValueError as error:
            reason = str(error)
            if skipped is None or "没读到商品" not in reason:
                raise
            skipped.append(f"{name}：{reason}")
            continue
        for line in converted.splitlines()[1:]:
            cells = line.split(",")
            if len(cells) < 6 or not cells[0].strip():
                continue
            product_id = cells[0].strip()
            free = int(cells[5] or 0)
            entry = merged.get(product_id)
            if entry is None:
                merged[product_id] = {"tags": {tag} if tag else set(), "free": free}
                continue
            if tag:
                entry["tags"].add(tag)
            if entry["free"] != free:
                raise ValueError(
                    f"商品 {product_id} 的坑位在不同导出表里对不上（{entry['free']} / {free}）："
                    "先把几张表按同一个时间点重新导出再排")
    if not merged:
        raise ValueError("导出表里没读到商品" +
                         (f"（跳过的表：{'；'.join(skipped)}）" if skipped else ""))
    lines = [CATEGORY_HEADER]
    for product_id, entry in merged.items():
        flags = ["1" if tag in entry["tags"] else "0" for tag in MATERIAL_CATEGORIES]
        lines.append(",".join([product_id, *flags, str(entry["free"])]))
    return "\n".join(lines) + "\n"


def _looks_like_export(text):
    head = str(text or "")[:4000]
    folded = head.casefold()
    return "商品素材坑位" in head or ("商品id" in folded and "素材id" in folded)


def _check_category_id_precision(product_id, line):
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[eE][+-]?[0-9]+", product_id):
        raise ValueError(
            f"分类表第 {line} 行商品 ID 使用了科学计数法，可能已丢失位数。"
            "请上传素材中心原始 XLSX，或提供保留完整商品 ID 的 CSV。")


def convert_material_export(text, *, file_name=""):
    """素材中心「搜推素材数据经营数据」导出表 → 中台分类快照 CSV。

    同一个商品每个素材一行 → 按商品去重；「商品素材坑位」写的是 已用/上限 → 空余 = 上限 - 已用
    （已用 > 上限 时按满了算，和扩展那边一个口径）。
    """
    rows = csv.reader(io.StringIO(text, newline=""), strict=True)
    headers = []
    for row in rows:
        values = [_text(value).lstrip("\ufeff").casefold() for value in row]
        if any(values):
            headers = values
            break
    if not headers:
        raise ValueError("素材中心导出表是空的")
    preview = " / ".join(headers[:8])
    product_column = _column(headers, _EXPORT_PRODUCT)
    if product_column is None:
        raise ValueError(f"素材中心导出表里找不到商品 ID 列（表头前几列：{preview}）")
    slot_column = _column(headers, _EXPORT_SLOTS)
    if slot_column is None:
        raise ValueError(f"素材中心导出表里找不到「商品素材坑位」列（表头前几列：{preview}）")
    tag = _export_tag(file_name)
    slots = {}
    for line, row in enumerate(rows, start=2):
        values = [_text(value) for value in row]
        if not any(values):
            continue
        product_id = values[product_column] if product_column < len(values) else ""
        if not re.fullmatch(r"[0-9]{6,20}", product_id):
            _check_category_id_precision(product_id, line)
            continue          # 导出表里的合计/备注行，跳过
        cell = values[slot_column] if slot_column < len(values) else ""
        match = re.fullmatch(r"([0-9]{1,6})\s*/\s*([0-9]{1,6})", cell)
        if not match:
            raise ValueError(
                f"素材中心导出表第 {line} 行「商品素材坑位」看不懂：{cell!r}（应是 已用/上限，如 3/9）")
        used, limit = int(match.group(1)), int(match.group(2))
        free = max(0, limit - min(used, limit))
        if product_id in slots and slots[product_id] != free:
            raise ValueError(
                f"商品 {product_id} 的坑位在导出表里出现两个值（{slots[product_id]} / {free}）")
        slots[product_id] = free
    if not slots:
        raise ValueError("素材中心导出表里没读到商品")
    lines = [CATEGORY_HEADER]
    for product_id, free in slots.items():
        flags = ["1" if tag == name else "0" for name in MATERIAL_CATEGORIES]
        lines.append(",".join([product_id, *flags, str(free)]))
    return "\n".join(lines) + "\n"


def coerce_categories_text(text, *, file_name=""):
    """手工上传的分类快照：中台格式直接用；素材中心导出表自动转换；都不像就报原来的错。"""
    try:
        read_categories(text, include_all=True)
        return text
    except ValueError as error:
        original = error
    if not _looks_like_export(text):
        raise original
    return convert_material_export(text, file_name=file_name)


def categories_text_from_bytes(data, name):
    """上传的字节 → CSV 文本（支持 .csv 和 .xlsx；导出表是 xlsx 也能读）。"""
    kind = _sniff(data, name)
    if kind == "text":
        return _decoded(data, name)
    if kind != "xlsx":
        raise ValueError(f"{name} 是老式 .xls，请另存为 .xlsx 或 CSV 再传")
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("读取 Excel 需要 openpyxl，也可以另存为 CSV") from exc
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法打开 {name}：不是有效的 .xlsx") from exc
    try:
        sheet = next((workbook[name] for name in ("明细数据", "data", "Sheet1")
                      if name in workbook.sheetnames), workbook.worksheets[0])
        out = io.StringIO()
        writer = csv.writer(out)
        for row in sheet.values:
            writer.writerow([_text(value) for value in row])
        return out.getvalue()
    finally:
        workbook.close()


def read_categories(text, *, include_all=False):
    """Read one or several memberships per product from a material-center snapshot.

    include_all=False（默认）：只返回带四个分类标签的商品（老口径，自动排期用它）。
    include_all=True：连没进分类的商品也返回（tags 可能是空列表），给「全量」商品池用。
    """
    rows = csv.reader(io.StringIO(text))
    headers = [_text(value).lstrip("\ufeff").casefold() for value in next(rows, ())]
    product_column = _column(headers, _PRODUCT, required=True)
    columns = {tag: _column(headers, (tag,), required=True) for tag in MATERIAL_CATEGORIES}
    memberships = {}
    for line, row in enumerate(rows, start=2):
        if not any(_text(value) for value in row):
            continue
        if len(row) <= max(product_column, *columns.values()):
            raise ValueError(f"分类表第 {line} 行列数不足")
        product_id = _text(row[product_column])
        if not re.fullmatch(r"[0-9]{6,20}", product_id):
            _check_category_id_precision(product_id, line)
            raise ValueError(f"分类表第 {line} 行商品 ID 无效")
        tags = set()
        for tag, index in columns.items():
            value = _text(row[index])
            if value == "1":
                tags.add(tag)
            elif value not in ("", "0"):
                raise ValueError(f"分类表第 {line} 行「{tag}」须填 0 或 1")
        if tags or include_all:
            memberships.setdefault(product_id, set()).update(tags)
    return {pid: [tag for tag in MATERIAL_CATEGORIES if tag in tags] for pid, tags in memberships.items()}


def categories_path(root, shop, day):
    _, slots = daily_paths(root, shop, day)
    return slots.with_name("categories.csv")


def _csv_text(path):
    return _decoded(path.read_bytes(), path.name)


def _workbook_products(source, name, kind, **scope):
    """从 Excel（路径或 BytesIO）读一张表；表名优先 data，其次唯一工作表。"""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("读取 Excel 需要 openpyxl，也可以另存为 CSV") from exc
    try:
        workbook = load_workbook(source, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"无法打开 {name}：不是有效的 .xlsx 工作簿") from exc
    try:
        if "data" in workbook.sheetnames:
            sheet = workbook["data"]
        elif len(workbook.worksheets) == 1:
            sheet = workbook.worksheets[0]
        else:
            raise ValueError(f"{name} 需要名为 data 的工作表，或仅有一个工作表")
        return _products(sheet.values, kind, **scope)
    finally:
        workbook.close()


def _xls_products(data, name, kind, **scope):
    """老式 .xls（Excel 97-2003，OLE2）：用 xlrd 读。"""
    try:
        import xlrd
    except ImportError as exc:
        raise ValueError(f"{name} 是老式 .xls（Excel 97-2003），中台没装 xlrd 读不了：请另存为 .xlsx 或 CSV") from exc
    try:
        book = xlrd.open_workbook(file_contents=data)
    except Exception as exc:
        raise ValueError(f"无法打开 {name}：不是有效的 .xls（可能是网页导出的假 Excel）") from exc
    if "data" in book.sheet_names():
        sheet = book.sheet_by_name("data")
    elif book.nsheets == 1:
        sheet = book.sheet_by_index(0)
    else:
        raise ValueError(f"{name} 需要名为 data 的工作表，或仅有一个工作表")

    def rows():
        for index in range(sheet.nrows):
            cells = sheet.row(index)
            out = []
            for cell in cells:
                if cell.ctype == xlrd.XL_CELL_DATE:
                    out.append(xlrd.xldate_as_datetime(cell.value, book.datemode).date().isoformat())
                elif cell.ctype == xlrd.XL_CELL_NUMBER and float(cell.value).is_integer():
                    out.append(int(cell.value))
                else:
                    out.append(cell.value)
            yield out

    return _products(rows(), kind, **scope)


def _workbook_gmv(path, **scope):
    return _workbook_products(path, path.name, "gmv", **scope)


def _sniff(data, name):
    """按内容判断是 xlsx、老的 xls，还是文本 CSV。"""
    if data[:2] == b"PK":
        return "xlsx"
    if data[:4] == b"\xd0\xcf\x11\xe0":
        return "xls"
    return "text"


def _decoded(data, name):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if text.lstrip()[:1] == "<":
            raise ValueError(f"{name} 是网页/HTML 导出的假 Excel，中台读不了：请另存为 CSV 或 .xlsx")
        return text
    raise ValueError(f"{name} 既不是 CSV 文本也不是 .xlsx：请另存为 CSV（UTF-8 或 GB18030）")


def _parse_source(kind, *, data=None, path=None, name="", **scope):
    """CSV / .xlsx / .xls 三选一 → (by_product, by_day)。"""
    if path is not None:
        path = Path(path)
        name = name or path.name
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            return _workbook_products(path, name, kind, **scope)
        if suffix == ".xls":
            return _xls_products(path.read_bytes(), name, kind, **scope)
        return _read_csv(_csv_text(path), kind, **scope)
    file_kind = _sniff(data, name)
    if file_kind == "xlsx":
        return _workbook_products(io.BytesIO(data), name, kind, **scope)
    if file_kind == "xls":
        return _xls_products(data, name, kind, **scope)
    return _read_csv(_decoded(data, name), kind, **scope)


def read_gmv_bytes(data, name="gmv.csv", *, day=None, days=1, shop=None, shop_name=None,
                   platform_shop_id=None):
    """上传上来的 GMV 文件（CSV / xlsx / xls 都行）→ [(统计日期 or None, {商品ID: GMV})]。"""
    scope = {"day": day, "days": days, "shop": shop, "shop_name": shop_name,
             "platform_shop_id": platform_shop_id}
    return list(_parse_source("gmv", data=data, name=name, **scope)[1].items())


def read_slots_bytes(data, name="slots.csv", *, day=None, shop=None, shop_name=None,
                     platform_shop_id=None):
    """上传上来的坑位文件（CSV / xlsx / xls 都行）→ {商品ID: 空余坑位}。"""
    scope = {"day": day, "shop": shop, "shop_name": shop_name, "platform_shop_id": platform_shop_id}
    return _parse_source("slots", data=data, name=name, **scope)[0]


def read_gmv_file(path, *, day=None, days=1, shop=None, shop_name=None,
                  platform_shop_id=None) -> list[tuple[str | None, dict[str, Decimal]]]:
    """读磁盘上的 gmv.csv / gmv.xlsx / gmv.xls（落地的每日文件）。"""
    scope = {"day": day, "days": days, "shop": shop, "shop_name": shop_name,
             "platform_shop_id": platform_shop_id}
    return list(_parse_source("gmv", path=path, **scope)[1].items())


def read_slots_file(path, *, day=None, shop=None, shop_name=None, platform_shop_id=None):
    """读磁盘上的 slots.csv / slots.xlsx（手工上传的、或扩展回执写进来的坑位快照）。"""
    scope = {"day": day, "shop": shop, "shop_name": shop_name, "platform_shop_id": platform_shop_id}
    return _parse_source("slots", path=path, **scope)[0]


def daily_paths(root, shop, day):
    """root/shop/YYYY-MM-DD 下的 (gmv 文件, slots 文件) 路径；gmv 可为 csv 或 xlsx。"""
    if not isinstance(shop, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", shop):
        raise ValueError("店铺 ID 无效")
    if not isinstance(day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
        raise ValueError("日期必须是 YYYY-MM-DD")
    date.fromisoformat(day)
    directory = Path(root).resolve() / shop / day
    gmv_path = directory / "gmv.csv"
    for suffix in (".xlsx", ".xls"):
        if not gmv_path.exists() and (directory / f"gmv{suffix}").exists():
            gmv_path = directory / f"gmv{suffix}"
    slot_path = directory / "slots.csv"
    if not slot_path.exists() and (directory / "slots.xlsx").exists():
        slot_path = directory / "slots.xlsx"
    return gmv_path, slot_path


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

