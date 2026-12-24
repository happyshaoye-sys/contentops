"""图文飞轮：滚动 GMV 门槛 + 搜推空位快照 → 建批（生图中心）→ 逐篇排队提交搜推。"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import buyershow, const, db, flywheel_inputs

CHINA_TZ = timezone(timedelta(hours=8))
PUBLISH_MODE = "flywheel_soutui"
GMV_DAYS_LIMIT = 90
SLOT_PROBE_MAX = 300
# 2026-12-23 运营：「图文飞轮自动运行时按照 GMV 排序每次最多 300 个」→ 随后改成「自动排期
# 每次最多 200 个商品，与手动保持一致；GMV 不等，有多少是多少，用最近 7 天；执行时间北京时间 19 点」。
AUTO_MAX_PRODUCTS = 200
AUTO_RUN_HOUR = 19          # 默认北京时间 19 点之后才自动排期（运营可在页面上改）
AUTO_HOUR_KEY = "flywheel_auto_hour"
AUTO_GMV_DAYS = 7           # 自动排期用最近 7 天已入库的 GMV（有多少算多少，不等待）
TAGGED_MIN_GMV = Decimal("500")
SLOT_CHECK_MAX_AGE = timedelta(minutes=5)
# 「拉素材分类」一次要打 45 个素材中心请求（2026-12-21 实测 40 秒），当天拉一次就够了。
# 同一天连点会把千牛打到「亲，访问太频繁，请稍后重试。」（2026-12-21 13:16、13:28 连点两次后中招），
# 所以手动拉有 30 分钟冷却；自动排期只在缺快照时才拉，不受影响。
CATEGORY_COOLDOWN = timedelta(minutes=30)
# 2026-12-22：这一轮（四分类 44 + GMV 达标 36 = 80 个请求）在第 15/36 批被 mtop 打断
# （「TIMEOUT::接口超时」，页面上弹「亲，访问太频繁，请稍后重试。」）。
# 关键漏洞：冷却只认**成功留下的快照文件**（category_snapshot 的 exists 才看 cooldown），
# 失败不留文件 → 立刻又能点「拉素材分类」→ 再打一遍 → 越打越凉。
# 所以失败也要记冷却，而且比成功更久（45 分钟）。
FAILURE_COOLDOWN = timedelta(minutes=45)
_next_intake = 0.0
_source_errors = {}


def business_day():
    return datetime.now(CHINA_TZ).date().isoformat()


def validate_shop(connection, shop):
    if not isinstance(shop, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", shop) or shop == const.DEFAULT_SHOP:
        raise ValueError("请选择已绑定平台店铺 ID 的具体店铺")
    row = connection.execute("SELECT label,platform_shop_id FROM shops WHERE shop_id=?", (shop,)).fetchone()
    if not row or not str(row["platform_shop_id"] or "").strip():
        raise ValueError("店铺尚未绑定平台店铺 ID")
    return {"shop_name": row["label"], "platform_shop_id": row["platform_shop_id"]}


def validate_day(value):
    try:
        day = date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as error:
        raise ValueError("业务日期须为 YYYY-MM-DD") from error
    if value != day or day > business_day():
        raise ValueError("请选择有效的业务日期")
    return day


def gmv_options(connection):
    """阈值和滚动窗口都走设置项，运营改完下一次排期即生效。"""
    try:
        days = int(db.get_setting(connection, "flywheel_gmv_days", 7))
    except (TypeError, ValueError):
        days = 7
    try:
        min_gmv = Decimal(str(db.get_setting(connection, "flywheel_min_gmv", 500)))
    except (InvalidOperation, TypeError, ValueError):
        min_gmv = Decimal("500")
    return {"days": max(1, min(GMV_DAYS_LIMIT, days)), "min_gmv": max(Decimal("0"), min_gmv)}


def _money_text(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _as_document(document):
    """接受 [(统计日, {商品: GMV})]，也接受裸 {商品: GMV}（视为无日期）。"""
    if isinstance(document, dict):
        return [(None, dict(document))]
    return [(stats_day, dict(products)) for stats_day, products in document]


def _store_gmv(connection, shop, day, document):
    """把本次上传的每日 GMV 落库（同一天再上传就整天覆盖），供滚动窗口求和。"""
    stamp = db.now()
    stored = []
    for stats_day, products in _as_document(document):
        target = stats_day or day
        connection.execute("DELETE FROM flywheel_gmv WHERE shop_id=? AND day=?", (shop, target))
        connection.executemany(
            "INSERT INTO flywheel_gmv (shop_id,day,product_id,gmv,updated_at) VALUES (?,?,?,?,?)",
            [(shop, target, product_id, str(amount), stamp) for product_id, amount in products.items()])
        stored.append(target)
    return stored


def _gmv_window(connection, shop, day, days):
    """近 days 天（含业务日当天）每商品 GMV 合计 + 窗口里实际有几天数据。"""
    start = (date.fromisoformat(day) - timedelta(days=days - 1)).isoformat()
    totals = {}
    covered = set()
    for row in connection.execute(
            "SELECT day, product_id, gmv FROM flywheel_gmv WHERE shop_id=? AND day>=? AND day<=?",
            (shop, start, day)):
        covered.add(row["day"])
        try:
            amount = Decimal(str(row["gmv"]))
        except (InvalidOperation, ValueError):
            continue
        totals[row["product_id"]] = totals.get(row["product_id"], Decimal("0")) + amount
    return totals, {"days": days, "start": start, "end": day, "covered_days": len(covered)}


def window_totals(connection, shop, day):
    """当前滚动窗口里已入库的 GMV 合计 + 窗口信息（不传新 GMV 时用它）。"""
    options = gmv_options(connection)
    return _gmv_window(connection, shop, day, options["days"])


def _reservations(connection, shop, day, *, exclude_day=None):
    # 快照未带采集时刻时，保守地扣掉当天已提交的篇，防止旧快照叠加占位。
    start = datetime.fromisoformat(day).replace(tzinfo=CHINA_TZ).astimezone(timezone.utc).isoformat()
    reservations = Counter(row[0] for row in connection.execute(
        "SELECT p.product_id FROM buyershow_posts p JOIN buyershow_runs r USING(run_id)"
        " LEFT JOIN flywheel_days f ON f.run_id=p.run_id WHERE r.shop_id=? AND ("
        " (p.soutui_status='published' AND p.soutui_at>=?) OR"
        " (p.soutui_status='uncertain') OR"
        " (f.phase='running' AND COALESCE(p.archived_at,'')=''"
        " AND COALESCE(p.soutui_status,'') NOT IN ('published','slot_full')"
        " AND (p.status IN ('new','submitted','generating','generated','unconfirmed') OR r.status='running')))",
        (shop, start)))
    reservations.update(row[0] for row in connection.execute(
        "SELECT json_extract(q.payload,'$.product_id') FROM rpa_queue q"
        " WHERE q.shop_id IN (?, ?) AND q.action IN ('soutui_image','soutui_video')"
        " AND q.status IN ('queued','claimed') AND json_valid(q.payload)"
        " AND json_extract(q.payload,'$.confirm')=1", (shop, const.DEFAULT_SHOP)))
    for row in connection.execute(
            "SELECT plan FROM flywheel_days WHERE shop_id=? AND phase='queued' AND day<>?",
            (shop, exclude_day or "")):
        # 2026-12-23：同一天可以有多批（人工反复排），同一个商品在两批里都要算占位 → 累加
        for item in json.loads(row[0])["products"]:
            reservations[item["product_id"]] += item["count"]
    return reservations


def gmv_pool_ids(connection, shop, day, *, gmv_day=None, gmv_days=7, min_gmv=None, limit=1500):
    """窗口内 GMV 达到门槛的商品 ID（按 GMV 降序）——「拉素材分类」只查这些商品的坑位和标签。

    为什么不整表：素材中心全店 11289 个商品，整表翻页 807 个请求，2026-12-21 实测第 108 页
    就被千牛打断（TIMEOUT，页面「访问太频繁」）；而 7 天窗口里有 GMV 的只有 600 来个、
    过 500 元的 358 个 —— 按商品 ID 查（condition.itemIds，一次 10 个）只要 30~70 个请求。
    返回 (商品ID 列表, 门槛)。
    """
    gmv_day = validate_day(gmv_day or day)
    days = int(gmv_days or 7)
    totals, window = _gmv_window(connection, shop, gmv_day, days)
    if not window["covered_days"]:
        raise ValueError("所选统计范围还没有商品 GMV")
    try:
        threshold = Decimal(str(min_gmv)) if min_gmv is not None else gmv_options(connection)["min_gmv"]
    except (InvalidOperation, ValueError) as error:
        raise ValueError("GMV 门槛无效") from error
    ranked = sorted((pid for pid, value in totals.items() if value > threshold),
                    key=lambda pid: (-totals[pid], pid))
    return ranked[:int(limit)], threshold


def pool_of(category_text, labels):
    """按「商品分类」挑候选池（2026-12-21 全量快照之后才有得选）。

      · labels=None → 老行为：只要带四个分类标签的商品（自动排期走这个）；
      · labels 里有「全量」→ 全店商品，不看标签；
      · 只写某几个标签 → 只要带这些标签的商品。
    返回 {商品ID: [标签…]}，全量时没标签的商品值是空列表。
    """
    if labels is None:
        return flywheel_inputs.read_categories(category_text)
    if not isinstance(labels, list) or any(not isinstance(item, str) for item in labels):
        raise ValueError("商品分类须为标签列表")
    raw = [str(item).strip() for item in labels if str(item).strip()]
    everything = any(item.lower() in ("全量", "all") for item in raw)
    wanted = [item for item in raw if item.lower() not in ("全量", "all")]
    unknown = [item for item in wanted if item not in flywheel_inputs.MATERIAL_CATEGORIES]
    if unknown:
        raise ValueError(f"不认识的商品分类：{'、'.join(unknown)}")
    if not everything and not wanted:
        raise ValueError("请至少选一个商品分类，或者选「全量」")
    rows = flywheel_inputs.read_categories(category_text, include_all=True)
    if everything and not wanted:
        return rows
    return {pid: tags for pid, tags in rows.items() if set(tags) & set(wanted)}


# 2026-12-23（运营口径，方案 A）：先排「搜推高价值 ∪ 重点待新增精选素材」（去重），
# 再排「全量」里剩下的；两组放同一份计划里，只是一组的商品排在前面、套数先占位。
PRIORITY_TAGS = ("搜推高价值", "重点待新增精选素材")


def priority_of(tags):
    """1 = 优先组（高价值 / 重点待新增），2 = 全量里的其他商品（没有标签信息时按 2 算）。"""
    return 1 if set(tags or []) & set(PRIORITY_TAGS) else 2


def _decimal_of(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _candidate_totals(connection, shop, day, document, categories, gmv_day, gmv_days):
    if categories is None:
        options = gmv_options(connection)
        _store_gmv(connection, shop, day, document)
        totals, window = _gmv_window(connection, shop, day, options["days"])
        return totals, window, options["min_gmv"]
    gmv_day = validate_day(gmv_day)
    if type(gmv_days) is not int or gmv_days not in (1, 7):
        raise ValueError("GMV 范围请选择单日或近 7 天")
    if gmv_day > day:
        raise ValueError("GMV 统计日不能晚于坑位快照日")
    start = (date.fromisoformat(gmv_day) - timedelta(days=gmv_days - 1)).isoformat()
    if any(stats_day and not start <= stats_day <= gmv_day for stats_day, _ in _as_document(document)):
        raise ValueError("商品 GMV 日期不在所选统计范围内")
    _store_gmv(connection, shop, gmv_day, document)
    totals, window = _gmv_window(connection, shop, gmv_day, gmv_days)
    if not window["covered_days"]:
        raise ValueError("所选统计范围还没有商品 GMV")
    # 候选池 = 这次选中的商品范围（全量模式就是全店商品）；tagged_products 是老名字，留着兼容
    window.update(tagged_products=len(categories), pool=len(categories),
                  matched_gmv=len(totals.keys() & categories.keys()))
    # 2026-12-21：门槛改走设置项（原来这里硬写 TAGGED_MIN_GMV=500，设置页那个「图文飞轮 GMV 门槛」
    # 对标签排期根本不生效）。默认还是 500，运营在设置页调低就能把池子放大。
    minimum = gmv_options(connection)["min_gmv"]
    return {pid: totals[pid] for pid in categories if pid in totals}, window, minimum


def scheduled_today(connection, shop, day):
    """今天已经排过 / 已提交过的商品（2026-12-24 用户要求：人工预览时要能看见这些 ID）。

    两处来源：
      · flywheel_days 当天所有批次（自动 + 人工）的 plan.products → 已排套数、第几批
      · buyershow_posts 当天已提交搜推的篇（soutui_status='published' 且 soutui_at 落在当天）
    预览时这些商品已经被 `_reservations` 扣过坑位，不再进候选；这里只是把它们摊开给运营看。
    """
    out = {}
    for row in connection.execute(
            "SELECT seq, phase, plan FROM flywheel_days WHERE shop_id=? AND day=? ORDER BY seq",
            (shop, day)):
        try:
            items = json.loads(row["plan"]).get("products") or []
        except (TypeError, ValueError, AttributeError):
            items = []
        for item in items:
            product_id = str(item.get("product_id") or "")
            if not product_id:
                continue
            entry = out.setdefault(product_id, {
                "product_id": product_id, "planned": 0, "published": 0,
                "batches": [], "phase": str(row["phase"] or "")})
            entry["planned"] += int(item.get("count") or 0)
            entry["phase"] = str(row["phase"] or "")
            seq = int(row["seq"] or 1)
            if seq not in entry["batches"]:
                entry["batches"].append(seq)
    start = datetime.fromisoformat(day).replace(tzinfo=CHINA_TZ).astimezone(timezone.utc).isoformat()
    for row in connection.execute(
            "SELECT p.product_id AS product_id, COUNT(*) AS n FROM buyershow_posts p"
            " JOIN buyershow_runs r USING(run_id)"
            " WHERE r.shop_id=? AND p.soutui_status='published' AND p.soutui_at>=?"
            " GROUP BY p.product_id", (shop, start)):
        product_id = str(row["product_id"] or "")
        if not product_id:
            continue
        entry = out.setdefault(product_id, {
            "product_id": product_id, "planned": 0, "published": 0, "batches": [], "phase": ""})
        entry["published"] = int(row["n"] or 0)
    return out


def make_plan(connection, shop, day, document, slots, *, categories=None, gmv_day=None, gmv_days=1,
              max_products=None, sort="priority"):
    """按所选日期范围汇总商品 GMV，再按空位计算套数。

    max_products：这一批最多放多少个商品（默认 buyershow.MAX_PRODUCTS=200；
    图文飞轮自动排期传 AUTO_MAX_PRODUCTS=300）。
    sort：priority（默认，手排用：高价值/重点先、组内按 GMV）/ gmv（自动排期用：一律按 GMV 从高到低）。
    """
    totals, window, minimum = _candidate_totals(connection, shop, day, document, categories, gmv_day, gmv_days)
    # 2026-12-22：分类表读到了、坑位却一个都对不上时，要明说到底缺什么，
    # 别只丢一句「缺坑位数据 N 个」（手工上传导出表那次就是这样卡住的）
    if categories is not None:
        if not slots:
            raise ValueError(
                f"分类表读到 {len(categories)} 个商品，但一个空余坑位都没读到："
                "手工上传的表要带「空余坑位」列（素材中心导出表的「商品素材坑位 已用/上限」会自动换算）")
        if not (set(slots) & set(categories)):
            raise ValueError(
                f"坑位表（{len(slots)} 个商品）和这次分类表的 {len(categories)} 个商品对不上："
                "两张表不是同一批商品，请检查上传的文件")
        window.update(slots_total=len(slots), slots_in_pool=len(set(slots) & set(categories)))
    window["min_gmv"] = _money_text(minimum)
    reservations = _reservations(connection, shop, day)
    eligible = sorted((pid for pid in totals if totals[pid] > minimum),
                      key=lambda pid: (-totals[pid], pid))
    products = []
    missing = 0
    full = 0
    for product_id in eligible:
        if product_id not in slots:
            missing += 1
            continue
        available = slots[product_id]
        reserved = reservations[product_id]
        count = min(buyershow.MAX_COUNT, max(0, available - reserved))
        if not count:
            full += 1        # 有坑位数据但都占满了：候选 0 时要说清楚是这个原因
        if count:
            products.append({"product_id": product_id, "gmv": str(totals[product_id]), "available": available,
                             "reserved": reserved, "count": count})
            if categories is not None:
                products[-1]["tags"] = categories[product_id]
    # 2026-12-23 运营口径（方案 A）：高价值 ∪ 重点待新增 去重后**先排**，全量里剩下的排后面；
    # 两组都在同一份计划里，只是一组的套数先占位、排在前面。
    for row in products:
        row["priority"] = priority_of(row.get("tags"))
    if sort == "gmv":
        # 2026-12-23 运营：自动运行按 GMV 从高到低排（不再按「高价值/重点」分组打头）
        products.sort(key=lambda row: (-_decimal_of(row["gmv"]), row["product_id"]))
    else:
        products.sort(key=lambda row: (row["priority"], -_decimal_of(row["gmv"]), row["product_id"]))
    selected = products[:int(max_products or buyershow.MAX_PRODUCTS)]
    plan = {"day": day, "products": selected, "total": sum(row["count"] for row in selected),
            "matched": len(eligible) - missing, "missing_slots": missing,
            # 2026-12-22：候选 0 的时候，运营要能一眼看出是「没 GMV 达标」「没坑位数据」还是「坑位都满了」
            "eligible": len(eligible), "full_slots": full,
            "priority_groups": {
                "first": {"label": "高价值 + 重点待新增（去重）",
                          "products": sum(1 for row in selected if row["priority"] == 1),
                          "count": sum(row["count"] for row in selected if row["priority"] == 1)},
                "second": {"label": "全量（其余商品）",
                           "products": sum(1 for row in selected if row["priority"] == 2),
                           "count": sum(row["count"] for row in selected if row["priority"] == 2)},
            },
            "deferred_products": len(products) - len(selected), "window": window}
    # 2026-12-24 用户问「自动任务排过的商品 ID，人工预览会不会有提示」——原来不会：
    # 它们只是被静默扣掉坑位、不进候选。现在把当天已经排过/已提交的摊开给页面看。
    scheduled = scheduled_today(connection, shop, day)
    plan["already_scheduled"] = [scheduled[key] for key in sorted(scheduled)][:400]
    plan["already_scheduled_count"] = len(scheduled)
    if categories is not None:
        plan["supports_selection"] = True
    plan["plan_id"] = hashlib.sha256(json.dumps([shop, plan], sort_keys=True).encode()).hexdigest()
    return plan


def queue_day(connection, shop, day, gmv, slots, *, expected_plan=None, automatic=False,
              categories=None, gmv_day=None, gmv_days=1, selected_product_ids=None):
    if day != business_day():
        raise ValueError("只可执行当前业务日的坑位快照")
    connection.execute("BEGIN IMMEDIATE")
    existing = connection.execute(
        "SELECT * FROM flywheel_days WHERE shop_id=? AND day=? ORDER BY seq DESC", (shop, day)).fetchall()
    if automatic:
        if existing:
            return _summary(connection, existing[0])     # 自动排期仍然每天只排一次
        if not connection.execute("SELECT 1 FROM flywheel_policy WHERE shop_id=? AND auto=1",
                                  (shop,)).fetchone():
            return None
    # 2026-12-23 用户要求：**人工可以反复排**，所以同一天允许多批（seq 递增）。
    # 但连点两下「启动」不能排两份一样的：预览出的 plan_id 一样就直接返回已有的那批。
    if existing and expected_plan is not None:
        try:
            if json.loads(existing[0]["plan"]).get("plan_id") == expected_plan:
                return _summary(connection, existing[0])
        except (TypeError, ValueError, KeyError):
            pass
    # 2026-12-23：自动排期一次最多 200 个商品、按 GMV 从高到低取
    #（手动排期仍按 buyershow.MAX_PRODUCTS=200、方案 A 的优先级排序）
    plan = make_plan(connection, shop, day, gmv, slots, categories=categories, gmv_day=gmv_day,
                     gmv_days=gmv_days, max_products=AUTO_MAX_PRODUCTS if automatic else None,
                     sort="gmv" if automatic else "priority")
    if expected_plan is not None and expected_plan != plan["plan_id"]:
        return None
    if selected_product_ids is not None:
        if (not isinstance(selected_product_ids, list) or not selected_product_ids
                or any(not isinstance(pid, str) for pid in selected_product_ids)):
            raise ValueError("请至少勾选一个商品")
        chosen = set(selected_product_ids)
        if not chosen <= {item["product_id"] for item in plan["products"]} or len(chosen) != len(selected_product_ids):
            raise ValueError("勾选的商品无效，请重新预览排期")
        plan["products"] = [item for item in plan["products"] if item["product_id"] in chosen]
        plan["total"] = sum(item["count"] for item in plan["products"])
    phase = "queued" if plan["total"] else "skipped"
    window = plan["window"]
    detail = ("等待生图中心建立批次" if plan["total"] else
              f"没有滚动 {window['days']} 日 GMV 超过 {window['min_gmv']} 元且搜推仍有空位的商品")
    seq = (existing[0]["seq"] if existing else 0) + 1
    plan["seq"] = seq
    stamp = db.now()
    connection.execute(
        "INSERT INTO flywheel_days (shop_id,day,seq,plan,phase,detail,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (shop, day, seq, json.dumps(plan, ensure_ascii=False), phase, detail, stamp, stamp))
    return {"day": day, "seq": seq, "run_id": None, "phase": phase, "planned": plan["total"],
            "published": 0, "detail": detail}


def _summary(connection, row):
    status = Counter(item[0] for item in connection.execute(
        "SELECT soutui_status FROM buyershow_posts WHERE run_id=?", (row["run_id"],)))
    plan = json.loads(row["plan"])
    return {"day": row["day"], "seq": int(row["seq"] or 1), "run_id": row["run_id"],
            "phase": row["phase"], "detail": row["detail"],
            "planned": plan["total"], "published": status["published"],
            "uncertain": status["uncertain"], "slot_full": status["slot_full"]}


def _pull_state_path(shop, day):
    path = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, validate_day(day))
    return path.with_name("categories.pull.json")


def record_category_pull(shop, day, ok, message=""):
    """记下这次拉取的结果。失败（尤其被限流）之后要冷却，不能立刻再打一遍（2026-12-22）。"""
    state = {"at": datetime.now(timezone.utc).isoformat(), "ok": bool(ok),
             "message": str(message or "")[:200]}
    try:
        path = _pull_state_path(shop, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError):
        return {}
    return state


def category_pull_state(shop, day):
    """上一次拉取的结果（成功/失败、几点、说了什么）。没有记录返回 {}。"""
    try:
        data = json.loads(_pull_state_path(shop, day).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _failure_cooldown_minutes(shop, day):
    """上次拉取**失败**之后还要等几分钟（成功过的快照有自己的 30 分钟冷却）。"""
    state = category_pull_state(shop, day)
    if not state or state.get("ok"):
        return 0, state
    try:
        at = datetime.fromisoformat(str(state.get("at") or ""))
    except ValueError:
        return 0, state
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    left = FAILURE_COOLDOWN - (datetime.now(timezone.utc) - at)
    seconds = max(0.0, left.total_seconds())
    minutes = int(seconds // 60) + (1 if seconds % 60 else 0) if seconds else 0
    return minutes, state


# 素材中心「导出数据」文件的文件名特征（本地兜底用，不联网）
LOCAL_EXPORT_GLOBS = ("*搜推素材数据经营数据*", "*高价值*.csv", "*店铺优选*.csv", "*超级新品*.csv",
                      "*重点待新增*.csv", "*优选*.csv", "*重点*.csv", "*全量*.csv",
                      "*高价值*.xlsx", "*优选*.xlsx", "*重点*.xlsx", "*全量*.xlsx")
# 运营每天把四张导出表放这里（2026-12-23 确认的实际目录：E:\09-集团店\04-运营\09-搜索坑位\<MMDD>\）
LOCAL_EXPORT_FOLDERS = (r"E:\09-集团店\04-运营\09-搜索坑位",)
# 文件名里的导出日期（…_20261223_….xlsx）
_EXPORT_DATE = re.compile(r"_(20[0-9]{6})(?:_|$)")


def local_export_files(folders=None, *, defaults=True):
    """本地的素材中心导出表，按修改时间从新到旧（默认 Downloads + inbox + 运营的搜索坑位目录）。"""
    roots = [Path(folder) for folder in (folders or [])]
    if defaults:
        roots = [Path(Path.home() / "Downloads"), db.DATA / "flywheel" / "inbox",
                 *[Path(folder) for folder in LOCAL_EXPORT_FOLDERS], *roots]
    seen = {}
    for root in roots:
        try:
            if not root.is_dir():
                continue
            for pattern in LOCAL_EXPORT_GLOBS:
                for path in root.rglob(pattern):
                    if path.is_file():
                        try:
                            seen[path.resolve()] = path.stat().st_mtime
                        except OSError:
                            continue
        except OSError:
            continue
    return [path for path, _ in sorted(seen.items(), key=lambda item: -item[1])]


# ---------------------------------------------------------------- 素材中心「导出数据」（2026-12-23 attach 抓包实测）
# 运营每天在素材中心一个一个点标签再点「导出数据」，四张表放 09-搜索坑位\<MMDD>\。
# 抓包确认：导出走的是两个独立 mtop 接口（**不是**那个会被限流的 item.list）：
#   ① mtop.taobao.guangguang.creator.download.task.create
#        data = {scene:"search_rcmd_material_data",
#                params:"{pageNo:1,pageSize:10,condition:'<分类条件>',statWindow:'1d'}",
#                source:"qn_material_center"}  → model.taskId
#   ② mtop.taobao.guangguang.creator.download.task.status  data = {taskId, source}
#        status 0（排队）→ 1（生成中）→ 完成时没有 status，直接给 fileName + fileUrl
#        （fileUrl 是带签名的 OSS 链接，约 2 分钟过期 → 必须马上下载）
# 页面拿到 fileUrl 后自己 <a download> 点一下；文件名不带分类前缀 → 落盘时按前缀重命名。
# 2026-12-23 补抓包：**「全部」那张的 statWindow 是 30d**（四个分类标签是 1d）。
#   页面在「全部」标签下点导出 → condition:{} + statWindow:"30d"
#   原来五张表一律写死 1d，全量那张任务的 status 一直卡在 1（生成中）直到超时 ——
#   两次导出都缺全量、快照缺的就是它。现在照页面原样发。
EXPORT_CONDITIONS = (
    ("高价值", '{"highValue":1}', "1d"),
    ("优选", '{"shopRecommend":1}', "1d"),
    ("重点", '{"tags":["highValueNeedSa"]}', "1d"),
    ("超级新品", '{"super":1}', "1d"),
    ("全量", "{}", "30d"),          # 全店 11289 个商品、1.4 MB，页面用的是 30 天窗口
)


def export_dir(shop, day):
    """当天导出文件落盘目录：data/flywheel/<店铺>/<业务日>/export/"""
    gmv_path, _ = flywheel_inputs.daily_paths(db.DATA / "flywheel", shop, validate_day(day))
    return gmv_path.parent / "export"


def save_export_file(shop, day, prefix, file_name, data):
    """存一份导出表（按分类前缀重命名：高价值-搜推素材数据经营数据_….xlsx）。"""
    name = str(file_name or "export.xlsx").replace("/", "_").replace("\\", "_")[:120]
    target = export_dir(shop, day) / f"{prefix}-{name}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def merge_export_dir(shop, day, *, write=True):
    """把当天 export 目录里的几张导出表合并成 categories.csv（标签按文件名前缀）。"""
    folder = export_dir(shop, day)
    if not folder.is_dir():
        return {}
    latest = {}
    for path in sorted(folder.glob("*"), key=lambda item: item.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        tag = flywheel_inputs._export_tag(path.name)
        if tag in latest:          # 同一分类只取最新的一份
            continue
        latest[tag] = path
    items, sources = [], []
    for tag, path in latest.items():
        try:
            text = flywheel_inputs.categories_text_from_bytes(path.read_bytes(), path.name)
        except (OSError, ValueError):
            continue
        items.append((text, path.name))
        sources.append(path.name)
    if not items:
        return {}
    skipped = []
    merged = (flywheel_inputs.merge_material_exports(items, skipped=skipped) if len(items) > 1
              else flywheel_inputs.convert_material_export(items[0][0], file_name=items[0][1]))
    rows = len(flywheel_inputs.read_categories(merged, include_all=True))
    slots = len(flywheel_inputs.read_slots(merged, allow_same_slots=True))
    if not rows:
        return {}
    target = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, validate_day(day))
    # 「全量」那张（文件名前缀 全量 → 标签是空串）是快照的底座：只有它带全店商品和坑位。
    # 缺它就只有几百个带标签的商品 —— 2026-12-23 实测过 4/5 张表到达的情况，
    # 这时候绝不能把当天已经有的快照（5001 行）覆盖成 300 行。
    complete = "" in latest
    kept_existing = False
    if write:
        if complete or not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(merged, encoding="utf-8")
        else:
            kept_existing = True
    return {"sources": sources, "rows": rows, "slots": slots, "text": merged, "skipped": skipped,
            "complete": complete, "kept_existing": kept_existing}


def _export_batch(files):
    """同一次导出的几张表 = 同一个日期串（没有日期串就同一个目录）。"""
    if not files:
        return []
    match = _EXPORT_DATE.search(files[0].stem)
    if match:
        key = match.group(1)
        return [path for path in files if (_EXPORT_DATE.search(path.stem) or [None, ""])[1] == key]
    return [path for path in files if path.parent == files[0].parent]


def _export_named(path):
    """把不带分类前缀的老导出当成「高价值」。"""
    if flywheel_inputs.has_export_prefix(path.name):
        return path.name
    return "高价值-" + path.name


def adopt_local_export(shop, day, *, folders=None, write=True, defaults=True):
    """用本地的素材中心导出表生成当天的分类快照（**不联网**）。

    2026-12-23：运营每天在素材中心一个一个点标签导出四张表
    （高价值 / 优选 / 重点 / 全量，文件名前缀区分），放同一目录；
    这里把**同一天的那一批**合并成一份快照：标签按文件名前缀打，
    全量那张提供全店商品和坑位，同一个商品坑位必须一致。
    """
    files = local_export_files(folders, defaults=defaults)
    if not files:
        return {}
    chosen = {}
    for path in _export_batch(files):
        name = _export_named(path)
        tag = flywheel_inputs._export_tag(name)
        if tag in chosen:            # 同一标签只取最新的一份（老导出会重复下两份）
            continue
        chosen[tag] = (path, name)
    items = []
    sources = []
    for tag, (path, name) in chosen.items():
        try:
            text = flywheel_inputs.categories_text_from_bytes(path.read_bytes(), path.name)
        except (OSError, ValueError):
            continue
        items.append((text, name))
        sources.append(path.name)
    if not items:
        return {}
    try:
        merged = (flywheel_inputs.merge_material_exports(items) if len(items) > 1
                  else flywheel_inputs.convert_material_export(items[0][0], file_name=items[0][1]))
    except ValueError:
        return {}
    rows = len(flywheel_inputs.read_categories(merged, include_all=True))
    slots = len(flywheel_inputs.read_slots(merged, allow_same_slots=True))
    if not rows:
        return {}
    if write:
        target = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, validate_day(day))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(merged, encoding="utf-8")
    return {"source": ", ".join(sources), "sources": sources, "rows": rows, "slots": slots,
            "text": merged}


def category_snapshot(shop, day):
    """当天商品分类快照的状态：有没有、多少行（全量）、其中带标签多少、几点拉的、还要等几分钟才能再拉。"""
    path = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, validate_day(day))
    try:
        stat = path.stat()
    except OSError:
        # 还没快照：如果上一次拉取失败过，也要按失败冷却（不然能连点，越点越凉）
        blocked, state = _failure_cooldown_minutes(shop, day)
        return {"exists": False, "rows": 0, "tagged": 0, "pulled_at": "", "cooldown_minutes": 0,
                "blocked_minutes": blocked,
                "blocked_reason": str(state.get("message") or "") if blocked else "",
                "last_attempt_at": str(state.get("at") or ""), "last_attempt_ok": state.get("ok")}
    rows = 0
    tagged = 0
    try:
        text = path.read_text(encoding="utf-8-sig")
        body = text.splitlines()[1:]
        rows = sum(1 for line in body if line.strip())
        # 带标签 = 四列里至少有一个 1（列序：商品ID,四个标签列,空余坑位）
        for line in body:
            cells = line.split(",")
            if any(cell.strip() == "1" for cell in cells[1:5]):
                tagged += 1
    except OSError:
        rows = 0
    left = (CATEGORY_COOLDOWN
            - (datetime.now(timezone.utc) - datetime.fromtimestamp(stat.st_mtime, timezone.utc)))
    seconds = max(0.0, left.total_seconds())
    return {"exists": True, "rows": rows, "tagged": tagged,
            "pulled_at": datetime.fromtimestamp(stat.st_mtime, CHINA_TZ).strftime("%Y-%m-%d %H:%M"),
            "cooldown_minutes": int(seconds // 60) + (1 if seconds % 60 else 0) if seconds else 0,
            "blocked_minutes": 0, "blocked_reason": "", "last_attempt_at": "", "last_attempt_ok": None}


def export_status(connection, shop, day):
    """最近一次「导出数据」到底成没成：队列状态 + 回执原话 + 落盘几张表 + 当天快照规模。

    2026-12-23 用户问「怎么知道导出是否成功」——原来只有点按钮那一下的 toast，
    刷新页面就什么都看不到了。这个块让页面随时能显示「上次导出几点、成没成、
    哪几张表到了、快照现在多少商品」。
    """
    row = connection.execute(
        "SELECT status, result, updated_at FROM rpa_queue WHERE shop_id=?"
        " AND action='flywheel_export' AND json_extract(payload,'$.day')=?"
        " ORDER BY created_at DESC LIMIT 1", (shop, day)).fetchone()
    receipt = {}
    if row:
        try:
            receipt = json.loads(row["result"] or "{}")
        except (TypeError, ValueError):
            receipt = {}
    folder = export_dir(shop, day)
    files = []
    if folder.is_dir():
        for path in sorted(folder.glob("*"), key=lambda item: item.stat().st_mtime, reverse=True):
            if not path.is_file():
                continue
            stat = path.stat()
            files.append({"name": path.name, "bytes": stat.st_size,
                          "at": datetime.fromtimestamp(stat.st_mtime, CHINA_TZ).strftime("%H:%M:%S")})
    prefixes = [prefix for prefix, _condition, _window in EXPORT_CONDITIONS]
    missing = [prefix for prefix in prefixes
               if not any(item["name"].startswith(prefix + "-") for item in files)]
    snapshot = category_snapshot(shop, day)
    return {"state": str(row["status"] or "") if row else "",
            "message": str(receipt.get("message") or ""),
            "at": str(row["updated_at"] or "")[:19].replace("T", " ") if row else "",
            "files": files[:8], "file_count": len(files), "total_files": len(prefixes),
            "missing": missing,
            "snapshot": {"exists": bool(snapshot.get("exists")), "rows": snapshot.get("rows", 0),
                         "tagged": snapshot.get("tagged", 0),
                         "pulled_at": snapshot.get("pulled_at", "")}}


def status(connection, shop):
    day = business_day()
    policy = connection.execute("SELECT auto FROM flywheel_policy WHERE shop_id=?", (shop,)).fetchone()
    runs = connection.execute("SELECT * FROM flywheel_days WHERE shop_id=?"
                              " ORDER BY day DESC, seq DESC LIMIT 20", (shop,))
    options = gmv_options(connection)
    totals, window = window_totals(connection, shop, day)
    recent = connection.execute("SELECT MAX(day) FROM flywheel_gmv WHERE shop_id=? AND day<=?",
                                (shop, day)).fetchone()[0]
    return {"shop": shop, "day": day, "latest_gmv_day": recent,
            "policy": {"auto": bool(policy and policy[0]), "hour": auto_hour(connection)},
            "runs": [_summary(connection, row) for row in runs],
            "options": {"min_gmv": _money_text(options["min_gmv"]), "gmv_days": options["days"]},
            "gmv": {**window, "products": len(totals),
                    "above_min": sum(1 for value in totals.values() if value > options["min_gmv"])},
            "categories": category_snapshot(shop, day),
            "export": export_status(connection, shop, day),
            "source": {"error": _source_errors.get((shop, day), "")}}


def auto_hour(connection):
    """自动排期的北京时间（0-23）。2026-12-24 用户要求：时间让运营自己在页面上定。"""
    try:
        hour = int(db.get_setting(connection, AUTO_HOUR_KEY, AUTO_RUN_HOUR))
    except (TypeError, ValueError):
        return AUTO_RUN_HOUR
    return hour if 0 <= hour <= 23 else AUTO_RUN_HOUR


def set_auto_hour(connection, hour):
    if type(hour) is not int or not 0 <= hour <= 23:
        raise ValueError("自动排期的时刻要选 0-23 点（北京时间）")
    db.set_setting(connection, AUTO_HOUR_KEY, hour)
    return {"hour": hour}


def set_auto(connection, shop, auto):
    if type(auto) is not bool:
        raise ValueError("自动执行开关须为布尔值")
    connection.execute("INSERT INTO flywheel_policy (shop_id,auto) VALUES (?,?)"
                       " ON CONFLICT(shop_id) DO UPDATE SET auto=excluded.auto", (shop, auto))
    _source_errors.pop((shop, business_day()), None)
    return {"policy": {"auto": auto}}


def intake():
    """服务运行期间重复检查当天落地文件，一次业务日只提交一份计划。

    2026-12-23 运营口径：**北京时间几点之后**才自动排期（默认 19 点，2026-12-24 起运营
    可以在页面上自己改，存 settings.flywheel_auto_hour）；最多 200 个商品（与手动一致）；
    GMV 不等 —— 用最近 7 天已入库的（有多少算多少，最新一天作为窗口右端）。
    """
    global _next_intake
    if time.monotonic() < _next_intake:
        return False
    _next_intake = time.monotonic() + 60
    day = business_day()
    now_hour = datetime.now(CHINA_TZ).hour
    with db.connect() as connection:
        if now_hour < auto_hour(connection):
            return False    # 还没到点（默认北京时间 19 点，页面上可改）
        shops = [row[0] for row in connection.execute(
            "SELECT p.shop_id FROM flywheel_policy p WHERE p.auto=1 AND NOT EXISTS ("
            "SELECT 1 FROM flywheel_days d WHERE d.shop_id=p.shop_id AND d.day=?)", (day,))]
    moved = False
    for shop in shops:
        try:
            with db.connect() as connection:
                scope = validate_shop(connection, shop)
                root = db.DATA / "flywheel"
                # GMV 不等：用最近 7 天已入库的，右端取库里最新的一天（今天没有就用昨天/前天…）
                latest = connection.execute(
                    "SELECT MAX(day) FROM flywheel_gmv WHERE shop_id=? AND day<=?",
                    (shop, day)).fetchone()[0]
                if not latest:
                    raise ValueError("还没有已入库的商品 GMV")
                gmv_day = str(latest)
                path = flywheel_inputs.categories_path(root, shop, day)
                if not path.exists():
                    from . import engine

                    # 2026-12-23：先走「导出数据」两条接口（download.task.create/status），
                    # 不碰会被限流的 item.list；导出回来合并成 categories.csv。
                    engine.enqueue_flywheel_export(connection, shop, day, **scope)
                    _source_errors[shop, day] = "等待扩展导出素材中心数据（5 张表）"
                    continue
                text = path.read_text(encoding="utf-8-sig")
                # 自动排期用「全量」商品池（含没打标签的），再按 GMV 从高到低取前 200 个
                categories = flywheel_inputs.read_categories(text, include_all=True)
                slots = (flywheel_inputs.read_slots(text, day=day, shop=shop, allow_same_slots=True, **scope)
                         if categories else {})
                moved = bool(queue_day(connection, shop, day, [], slots, automatic=True,
                                       categories=categories, gmv_day=gmv_day,
                                       gmv_days=AUTO_GMV_DAYS)) or moved
        except (ValueError, OSError) as error:
            _source_errors[shop, day] = str(error) if isinstance(error, ValueError) else "等待当天的 GMV 和坑位快照"
        else:
            _source_errors.pop((shop, day), None)
    return moved


def _update(connection, row, phase, detail, run_id=None):
    connection.execute("UPDATE flywheel_days SET phase=?, detail=?, run_id=COALESCE(?,run_id), updated_at=?"
                       " WHERE shop_id=? AND day=? AND seq=?",
                       (phase, detail, run_id, db.now(), row["shop_id"], row["day"], int(row["seq"] or 1)))


def _start_batch(connection, row):
    from . import engine

    if row["day"] != business_day():
        _update(connection, row, "attention", "坑位快照已过期，未建批")
        return True
    plan = json.loads(row["plan"])
    product_ids = [item["product_id"] for item in plan["products"]]
    check_id = plan.get("slot_check_id")
    if check_id:
        check = connection.execute("SELECT * FROM rpa_queue WHERE rpa_id=? AND shop_id=? AND action='flywheel_slots'",
                                   (check_id, row["shop_id"])).fetchone()
        if check and check["status"] in ("queued", "claimed"):
            return False
        if not check or check["status"] != "done":
            detail = "生图前复查坑位失败，请核对扩展和店铺连接"
            try:
                receipt = json.loads(check["result"]) if check else {}
            except (TypeError, ValueError):
                receipt = {}
            if isinstance(receipt, dict) and receipt.get("error_type") == "flywheel_slots_platform_blocked":
                detail = "千牛要求验证或限制访问，已停止本次坑位复查。恢复访问后再核对。"
            _update(connection, row, "attention", detail)
            return True
        if datetime.now(timezone.utc) - datetime.fromisoformat(check["updated_at"]) > SLOT_CHECK_MAX_AGE:
            check_id = None
    if not check_id:
        plan["slot_check_id"] = engine.enqueue_flywheel_slots(
            connection, row["shop_id"], product_ids, row["day"], preflight=True)
        connection.execute("UPDATE flywheel_days SET plan=? WHERE shop_id=? AND day=? AND seq=?",
                           (json.dumps(plan, ensure_ascii=False), row["shop_id"], row["day"],
                            int(row["seq"] or 1)))
        _update(connection, row, "queued", "等待扩展复查生图前的最新坑位")
        return True

    try:
        facts = json.loads(check["result"])["facts"]
        shop_name = validate_shop(connection, row["shop_id"])["shop_name"]
        if (facts["day"] != row["day"] or facts["shop_id"] != row["shop_id"]
                or facts.get("verified_shop_name") != shop_name):
            raise ValueError("复查回执的店铺或日期不匹配")
        fresh = slot_availability(facts["slots"], product_ids)
        if fresh.keys() != set(product_ids):
            raise ValueError("有候选商品缺少最新坑位")
    except (KeyError, TypeError, ValueError) as error:
        _update(connection, row, "attention", f"生图前复查未完成：{error}")
        return True

    reservations = _reservations(connection, row["shop_id"], row["day"], exclude_day=row["day"])
    counts = {}
    for item in plan["products"]:
        pid = item["product_id"]
        count = min(item["count"], max(0, fresh[pid] - reservations[pid]))
        if count:
            counts[pid] = count
    if not counts:
        _update(connection, row, "skipped", "生图前复查后没有可用坑位")
        return True
    try:
        result = buyershow.create_run(connection, row["shop_id"], [{"product_id": pid} for pid in counts],
                                      count=1, counts=counts, publish_mode=PUBLISH_MODE,
                                      defer_references=True, max_products=AUTO_MAX_PRODUCTS)
    except ValueError as error:
        if row["detail"] != str(error):
            _update(connection, row, "queued", str(error))
        return False
    plan["original_total"] = plan["total"]
    plan["products"] = [{**item, "available": fresh[pid], "reserved": reservations[pid], "count": counts[pid]}
                        for item in plan["products"] if (pid := item["product_id"]) in counts]
    plan["total"] = sum(counts.values())
    connection.execute("UPDATE flywheel_days SET plan=? WHERE shop_id=? AND day=? AND seq=?",
                       (json.dumps(plan, ensure_ascii=False), row["shop_id"], row["day"],
                        int(row["seq"] or 1)))
    _update(connection, row, "running", f"坑位复查后排入 {plan['total']} 套，等待出图和搜推回执", result["run_id"])
    return True


def _publish_ready(connection, row):
    from . import engine

    run_id, shop = row["run_id"], row["shop_id"]
    posts = connection.execute("SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id,idx", (run_id,)).fetchall()
    run = connection.execute("SELECT status FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    waiting = False
    published = 0
    blockers = set()
    for post in posts:
        if post["soutui_status"] in ("slot_full", "uncertain"):
            blockers.add(post["product_id"])
    first_ready = {}
    for post in posts:
        if post["soutui_status"] == "published":
            published += 1
            continue
        if post["archived_at"]:
            continue
        auto = buyershow._auto_state(post)
        if post["soutui_status"] == "queued" or auto.get("state") == "regen":
            waiting = True
            blockers.add(post["product_id"])
        elif not post["soutui_status"] and post["status"] == "generated" and not post["regen_plan"]:
            first_ready.setdefault(post["product_id"], post)
    order = [item["product_id"] for item in json.loads(row["plan"])["products"]]
    for pid in order:
        if pid in blockers or pid not in first_ready:
            continue
        in_flight = connection.execute(
            "SELECT 1 FROM rpa_queue WHERE status IN ('queued','claimed') AND shop_id IN (?,?)"
            " AND action IN ('soutui_image','soutui_video') AND json_valid(payload)"
            " AND json_extract(payload,'$.product_id')=? LIMIT 1",
            (shop, const.DEFAULT_SHOP, pid)).fetchone()
        if in_flight:
            waiting = True
            continue
        post = first_ready[pid]
        idx = post["idx"]
        flags = buyershow.soutui_ai_flags(post)
        picks = [index for index in range(4) if index + 1 not in flags]
        if not post["title"] or not post["body"]:
            rpa_id, error = None, "标题或正文为空"
        elif len(picks) < buyershow.SOUTUI_MIN_IMAGES:
            rpa_id, error = None, "可提交图片不足 3 张"
        else:
            rpa_id, error = engine.enqueue_soutui_image(connection, run_id, pid, idx,
                                                       dry_run=False, picks=picks)
        connection.execute("UPDATE buyershow_posts SET soutui_status=?, soutui_detail=?, updated_at=?"
                           " WHERE run_id=? AND product_id=? AND idx=?",
                           ("queued" if rpa_id else "failed", json.dumps({"reason": error}, ensure_ascii=False)
                            if error else "", db.now(), run_id, pid, idx))
        return True
    if waiting or (run and run[0] == "running"):
        return False
    planned = json.loads(row["plan"])["total"]
    _update(connection, row, "done" if published == planned else "attention",
            f"搜推提交成功回执 {published}/{planned} 篇" + ("，其余篇见生图中心" if published != planned else ""))
    return True


def slot_candidates(connection, shop, day, gmv=None, *, categories=None, gmv_day=None, gmv_days=1):
    """要探测坑位的商品：滚动 GMV 超过门槛的商品，按 GMV 降序，最多 SLOT_PROBE_MAX 个。"""
    totals, _, minimum = _candidate_totals(connection, shop, day, gmv or [], categories, gmv_day, gmv_days)
    ranked = sorted((pid for pid in totals if totals[pid] > minimum),
                    key=lambda pid: (-totals[pid], pid))
    return ranked[:SLOT_PROBE_MAX], len(ranked)


def slot_availability(rows, product_ids):
    expected = set(product_ids)
    result = {}
    for row in rows:
        pid = str(row["product_id"])
        if pid not in expected:
            continue
        used, limit = row["used_slots"], row["max_slots"]
        if type(used) is not int or type(limit) is not int or min(used, limit) < 0:
            raise ValueError(f"商品 {pid} 的坑位数据无效")
        free = max(0, limit - used)
        if pid in result and result[pid] != free:
            raise ValueError(f"商品 {pid} 的坑位数据不一致")
        result[pid] = free
    return result


def write_slots(shop, day, rows):
    """把扩展读回的坑位写进 data/flywheel/<shop>/<day>/slots.csv（和手工上传同一个入口）。

    平台偶尔给出「已用 > 上限」（2026-12-18 实测 1090506359491 是 已用 9 / 上限 3，
    已用像是自营内容总数、上限是搜推坑位数）：按「满了」处理（已用记成上限 → 空位 0），
    不能因为一行脏数据把整份快照拒掉（否则 slots.csv 一行都写不进去）。
    """
    if not isinstance(shop, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", shop):
        raise ValueError("店铺 ID 无效")
    validate_day(day)
    lines = ["商品ID,已用坑位,坑位上限"]
    written = 0
    for row in rows or []:
        product_id = str((row or {}).get("product_id") or "")
        if not re.fullmatch(r"[0-9]{6,20}", product_id):
            raise ValueError(f"坑位快照里的商品 ID 无效：{product_id or '空'}")
        try:
            used, limit = int(row["used_slots"]), int(row["max_slots"])
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"坑位快照缺已用坑位或坑位上限：{product_id}") from error
        if used < 0 or limit < 0:
            raise ValueError(f"坑位数不能为负：{product_id} 已用 {used} / 上限 {limit}")
        lines.append(f"{product_id},{min(used, limit)},{limit}")
        written += 1
    directory = db.DATA / "flywheel" / shop / day
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "slots.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\n")
    return path, written


def write_categories(shop, day, rows):
    """把扩展读回的分类快照写进 data/flywheel/<shop>/<day>/categories.csv。

    2026-12-21 起是**全量**快照：全店商品都写进来，没进四个分类的商品四列写 0
    （运营既能选「全量」生图，也能只看带标签的那批）。同一个文件顺带就是坑位快照：
    末尾的「空余坑位」列是这批商品当前的空位。
    """
    path = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, validate_day(day))
    tags = flywheel_inputs.MATERIAL_CATEGORIES
    lines = [",".join(("商品ID", *tags, "空余坑位"))]
    seen = set()
    for row in rows:
        pid, labels = row["product_id"], row.get("tags") or []
        if not isinstance(pid, str) or not re.fullmatch(r"[0-9]{6,20}", pid) or pid in seen:
            raise ValueError("分类快照商品 ID 无效或重复")
        if not isinstance(labels, list) or any(label not in tags for label in labels):
            raise ValueError(f"商品 {pid} 的分类无效")
        seen.add(pid)
        free = slot_availability([row], [pid])[pid]
        lines.append(",".join((pid, *("1" if tag in labels else "0" for tag in tags), str(free))))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8-sig",
                                     newline="\n", delete=False) as file:
        file.write("\n".join(lines) + "\n")
    temporary = Path(file.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return len(seen)


ATTENTION_LOOKBACK_DAYS = 14     # 「需核对」的批次继续跟这么多天（回执晚到也能自动收尾）


def _settled_state(connection, row):
    """按最新的帖子状态算出这批该是 running / attention / done（不改库，只给结论）。"""
    posts = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx", (row["run_id"],)).fetchall()
    run = connection.execute("SELECT status FROM buyershow_runs WHERE run_id=?", (row["run_id"],)).fetchone()
    planned = json.loads(row["plan"])["total"]
    # 同一个商品有一篇坑位满了，这个商品剩下的篇就不会再提交（_publish_ready 里的 blockers 口径）
    slot_blocked = {post["product_id"] for post in posts if post["soutui_status"] == "slot_full"}
    unsure_blocked = {post["product_id"] for post in posts if post["soutui_status"] == "uncertain"}
    published = slot_full = human = pending = 0
    for post in posts:
        status = str(post["soutui_status"] or "")
        if status == "published":
            published += 1
            continue
        if status == "slot_full":
            slot_full += 1                # 平台坑位满，发不出去，不用人管（通常也已归档）
            continue
        if post["archived_at"]:
            continue                      # 归档了：不再处理，也不算没做完
        if status == "uncertain":
            human += 1                    # 提交成功与否不确定，要人去平台看一眼
            continue
        auto = buyershow._auto_state(post)
        if status == "queued" or auto.get("state") == "regen":
            pending += 1
            continue
        if not status and post["status"] in ("new", "submitted", "generating", "generated", "unconfirmed"):
            if post["product_id"] in slot_blocked or post["product_id"] in unsure_blocked:
                continue                  # 同商品另一篇已经占掉坑位/待核对了，这篇不会再发
            pending += 1
            continue
        if status == "failed" or post["status"] == "failed":
            human += 1                    # 例：「图片已上传，但『确认』没点成」
    head = f"搜推提交成功 {published}/{planned} 篇"
    if slot_full:
        head += f"，坑位已满 {slot_full} 篇"
    if pending or (run and run[0] == "running"):
        return "running", f"{head}，还有 {pending or 1} 篇在读图/等回执"
    if human:
        return "attention", f"{head}，{human} 篇要人看一眼（去生图中心）"
    return "done", f"{head}，本批已结束"


def settle(connection, *, days=ATTENTION_LOOKBACK_DAYS):
    """把「需核对 / 处理中」的批次按最新帖子状态重算一遍（2026-12-21）。

    修的是「状态不联动」：批次一旦被写成 attention 就没人再管了——tick() 只翻
    queued/running 的行，所以 12-19 那批 93 篇全发完（published 93/93）了，
    执行记录里还挂着「需核对 · 82/93」。现在每次 tick（以及打开页面）都会重算最近这些天
    的 attention/running 批次：全都有结论就自动改成「已完成」，有失败的才继续「需核对」。
    返回改了几行。
    """
    day_from = (date.fromisoformat(business_day()) - timedelta(days=days)).isoformat()
    changed = 0
    for row in connection.execute(
            "SELECT * FROM flywheel_days WHERE run_id IS NOT NULL AND run_id<>''"
            " AND phase IN ('attention','running','done') AND day>=? ORDER BY day DESC", (day_from,)).fetchall():
        phase, detail = _settled_state(connection, row)
        if phase == row["phase"] and detail == (row["detail"] or ""):
            continue
        _update(connection, row, phase, detail)
        changed += 1
    return changed


def tick():
    moved = intake()
    with db.connect() as connection:
        rows = connection.execute("SELECT * FROM flywheel_days WHERE phase IN ('queued','running')"
                                  " ORDER BY day, seq, created_at").fetchall()
        for row in rows:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute("SELECT * FROM flywheel_days WHERE shop_id=? AND day=? AND seq=?",
                                         (row["shop_id"], row["day"], row["seq"])).fetchone()
            if current["phase"] == "queued":
                moved = _start_batch(connection, current) or moved
            elif current["phase"] == "running":
                moved = _publish_ready(connection, current) or moved
            connection.commit()
        # 落过 attention 的批次也要继续跟：回执晚到、人工处理完，状态得自己跟上
        if settle(connection):
            connection.commit()
            moved = True
    return moved
