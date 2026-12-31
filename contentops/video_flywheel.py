"""视频飞轮：每天北京时间固定时刻扫视频目录 → 款号匹配商品 ID（一对多按 7 日 GMV 最高）→ 自动发光合。

和图文飞轮（图文）的区别：
  图文：搜推空位 + GMV 门槛 → 建买家秀批 → 出图 → 提交搜推。
  视频：共享盘里的成片（文件名带款号）→ 表里找商品 ID → 直接进视频仓库并排队发光合。

三条口径（2026-12-19 用户确认）：
  · 文件名里认不出款号就**忽略**（不猜、不用目录名兜底）；
  · 同一个款号一天多条视频**不限量**，有几条发几条；
  · 一个款号对应多个商品 ID 时，挂**最近 7 天 GMV 最高**的那个；
    款号变体按「长款号优先」精确匹配（库里同时有 B0625B5OTE2 和 B0625B5OTE2-1，是不同商品）；
  · 商品缺标题（素材库没采到）**只警告不拦**，文案用通用稿照发。

数据来源：
  · 款号 → 商品 ID：`style_mappings`（扩展采商品详情商家编码 / CSV 导入）
  · 商品 ID → GMV：`flywheel_gmv`（图文飞轮同一份每日 GMV 上传，滚动窗口直接复用）
  · 视频仓库 / 光合：`videos.import_local` + `videos.publish(targets=["guanghe"])`
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from . import copy_guard, const, db, flywheel, localfiles, style_catalog, videos

CHINA_TZ = timezone(timedelta(hours=8))
DEFAULT_TIME = "23:00"
DEFAULT_LOOKBACK = 1
LOOKBACK_LIMIT = 14
GMV_DAYS = 7
# 用户 2026-12-19 给的四个目录（共享盘，运营每天往这里丢成片）
DEFAULT_DIRS = (
    r"\\10.1.22.253\图片视频\视频\抖音\2026年\巨量百应切片\12月",
    r"\\10.1.22.253\图片视频\视频\抖音\2026年\超级编导切片\12月",
    r"\\10.1.22.253\图片视频\视频\抖音\2026年\AI视频\抖音AI\抖音AI-百家好&ROEM\2026年\12月",
    r"\\10.1.22.253\图片视频\视频\抖音\2026年\AI视频\即梦AI\即梦AI-百家好&ROEM\2026年\12月\12.15",
)
TIME_RE = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_next_tick = 0.0


class VideoFlywheelError(ValueError):
    """参数不对（给接口返回 400 用）。"""


# 2026-12-28：localfiles.scan 默认 MAX_FILES=800。官旗主号 12月 有 1301 个视频，
# rglob 顺序里只排到 12月25日 → 12月26/27/28日 三个文件夹整个被截掉
# （12月28日 里 7 条「小鲍…」一条都没扫到，只扫到根目录 4 条「吴…」）。
# localfiles.scan 允许传 limit（上限 5000），这里显式要 5000，并在截断时写进 problems。
SCAN_LIMIT = 5000

# 2026-12-29 运营：
#  · 文件名含「女装 / 女装店 / 天猫女装」的视频不发（飞轮只发光合，不推这些）；
#  · 光合每天最多 80 条：本次可发的按近 7 日 GMV（销售）降序，只取前 N（N = 80 − 今天已排队/已发）；
#  · 已发布/已排队一律屏蔽（见 published_state），重复扫描不会重复发。
SKIP_NAME_WORDS = ("女装", "女装店", "天猫女装")
DAILY_LIMIT = 80


# ---------------------------------------------------------------- 表
def ensure_tables(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS video_flywheel_policy (
            shop_id TEXT PRIMARY KEY, auto INTEGER NOT NULL DEFAULT 0,
            dry_run INTEGER NOT NULL DEFAULT 0, at_time TEXT NOT NULL DEFAULT '23:00',
            lookback_days INTEGER NOT NULL DEFAULT 1, dirs TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS video_flywheel_files (
            path TEXT PRIMARY KEY, shop_id TEXT NOT NULL DEFAULT '', day TEXT NOT NULL DEFAULT '',
            file_name TEXT NOT NULL DEFAULT '', style_code TEXT NOT NULL DEFAULT '',
            product_id TEXT NOT NULL DEFAULT '', gmv TEXT NOT NULL DEFAULT '',
            candidates TEXT NOT NULL DEFAULT '', video_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS video_flywheel_runs (
            shop_id TEXT NOT NULL, day TEXT NOT NULL, ran_at TEXT NOT NULL DEFAULT '',
            scanned INTEGER NOT NULL DEFAULT 0, matched INTEGER NOT NULL DEFAULT 0,
            queued INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0,
            manual INTEGER NOT NULL DEFAULT 0, batch_id TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT '', PRIMARY KEY (shop_id, day)
        );
    """)
    # 2026-12-19：手动点「立即跑一次」不该占掉当天的自动跑批名额 —— 加 manual 列区分
    try:
        connection.execute("ALTER TABLE video_flywheel_runs ADD COLUMN manual INTEGER NOT NULL DEFAULT 0")
    except Exception:  # noqa: BLE001 - 列已存在（或其他方言）就不用管
        pass
    try:
        connection.execute("ALTER TABLE video_flywheel_runs ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
    except Exception:  # noqa: BLE001 - 列已存在（或其他方言）就不用管
        pass


def business_day():
    return datetime.now(CHINA_TZ).date().isoformat()


def _minutes(text, default=None):
    match = TIME_RE.match(str(text or "").strip())
    if not match:
        return default
    return int(match.group(1)) * 60 + int(match.group(2))


def _clean_dirs(value):
    """目录清单：必须是绝对路径字符串，去重保序。"""
    items = value if isinstance(value, (list, tuple)) else str(value or "").splitlines()
    out = []
    for raw in items:
        text = str(raw or "").strip().strip('"').strip("'")
        if not text:
            continue
        path = Path(text)
        if not path.is_absolute():
            raise VideoFlywheelError(f"视频目录必须是绝对路径（含盘符或 \\\\服务器\\共享）：{text[:60]}")
        if text not in out:
            out.append(text)
    if len(out) > 20:
        raise VideoFlywheelError("视频目录一次最多 20 个")
    return out


def policy(connection, shop):
    ensure_tables(connection)
    row = connection.execute("SELECT * FROM video_flywheel_policy WHERE shop_id=?", (shop,)).fetchone()
    if row is None:
        return {"shop": shop, "auto": False, "dry_run": False, "at_time": DEFAULT_TIME,
                "lookback_days": DEFAULT_LOOKBACK, "dirs": list(DEFAULT_DIRS)}
    try:
        dirs = json.loads(row["dirs"] or "[]")
    except (TypeError, ValueError):
        dirs = []
    return {"shop": shop, "auto": bool(row["auto"]), "dry_run": bool(row["dry_run"]),
            "at_time": str(row["at_time"] or DEFAULT_TIME),
            "lookback_days": int(row["lookback_days"] or DEFAULT_LOOKBACK),
            "dirs": [str(item) for item in dirs] or list(DEFAULT_DIRS)}


def set_policy(connection, shop, payload):
    """只改传进来的字段；开关、时间、回溯天数、目录都能单独改。"""
    ensure_tables(connection)
    current = policy(connection, shop)
    update = dict(current)
    if "auto" in payload:
        if not isinstance(payload["auto"], bool):
            raise VideoFlywheelError("auto 必须是布尔值")
        update["auto"] = payload["auto"]
    if "dry_run" in payload:
        if not isinstance(payload["dry_run"], bool):
            raise VideoFlywheelError("dry_run 必须是布尔值")
        update["dry_run"] = payload["dry_run"]
    if "at_time" in payload:
        value = str(payload["at_time"] or "").strip()
        if _minutes(value) is None:
            raise VideoFlywheelError("触发时间格式应为 HH:MM（例如 23:00）")
        update["at_time"] = value
    if "lookback_days" in payload:
        try:
            days = int(payload["lookback_days"])
        except (TypeError, ValueError):
            raise VideoFlywheelError("回溯天数必须是整数") from None
        if not 1 <= days <= LOOKBACK_LIMIT:
            raise VideoFlywheelError(f"回溯天数须在 1–{LOOKBACK_LIMIT} 之间")
        update["lookback_days"] = days
    if "dirs" in payload:
        dirs = _clean_dirs(payload["dirs"])
        if not dirs:
            raise VideoFlywheelError("至少要有一个视频目录")
        update["dirs"] = dirs
    connection.execute(
        "INSERT INTO video_flywheel_policy (shop_id, auto, dry_run, at_time, lookback_days, dirs,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(shop_id) DO UPDATE SET"
        " auto=excluded.auto, dry_run=excluded.dry_run, at_time=excluded.at_time,"
        " lookback_days=excluded.lookback_days, dirs=excluded.dirs, updated_at=excluded.updated_at",
        (shop, int(update["auto"]), int(update["dry_run"]), update["at_time"],
         int(update["lookback_days"]), json.dumps(update["dirs"], ensure_ascii=False), db.now()))
    return update


# ---------------------------------------------------------------- 款号
def style_map(connection):
    """款号（大写去空格）→ 商品 ID 列表。一个款号可能对多个商品。"""
    mapping = {}
    for row in connection.execute("SELECT product_id, style_code FROM style_mappings"):
        code = str(row["style_code"] or "").strip().upper()
        product_id = str(row["product_id"] or "").strip()
        if code and product_id:
            mapping.setdefault(code, set()).add(product_id)
    return {code: sorted(ids) for code, ids in mapping.items()}


def match_style_code(name, mapping):
    """从文件名里认款号：**长款号优先**，所以 B0625B5OTE2-1 不会被 B0625B5OTE2 抢走。

    认不出来返回空串（调用方按「忽略这个文件」处理）。
    """
    stem = _stem(name)
    for code in sorted(mapping, key=len, reverse=True):
        if code and code in stem:
            return code
    return ""


def _stem(name):
    stem = str(name or "").upper()
    for suffix in (".MP4", ".MOV", ".WEBM", ".MKV", ".AVI", ".M4V"):
        if stem.endswith(suffix):
            return stem[: -len(suffix)]
    return stem


# 文件名里的款号都是「1~2 个字母 + 3~5 位数字 + 字母数字/连字符」（B0625B5DLY2、B1476H55642）
_CODE_GUESS = re.compile(r"[A-Z]{1,2}[0-9]{3,5}[A-Z0-9-]{2,14}")


def guess_style_code(name):
    """文件名里「像款号」的那一段（查表没命中时用它写原因，方便运营去补款号）。"""
    found = _CODE_GUESS.findall(_stem(name))
    return max(found, key=len) if found else ""


# ---------------------------------------------------------------- GMV
def gmv_window(connection, shop, day, days=GMV_DAYS):
    """近 days 天（到业务日**前一天**为止，当天 GMV 还没出）每商品 GMV 合计。"""
    end = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    return flywheel._gmv_window(connection, shop, end, days)


def _gmv_text(value):
    try:
        return str(Decimal(str(value)).quantize(Decimal("0.01")))
    except Exception:  # noqa: BLE001
        return "0.00"


def pick_product(connection, product_ids, totals):
    """一个款号对多个商品 ID 时，选最近 7 天 GMV 最高的那个。

    全部没有 GMV（或都是 0）时不再是「GMV 最高」，退两步：
      1) 视频仓库里最近发过视频的那个（运营最近在用的链接）；
      2) 还不行就取商品 ID 最小的那个，保证每次结果一致。
    返回 (商品 ID, 原因, candidates 明细)。
    """
    rows = []
    for product_id in product_ids:
        value = totals.get(product_id)
        rows.append({"product_id": product_id,
                     "gmv": _gmv_text(value) if value is not None else ""})
    if len(rows) == 1:
        only = rows[0]
        reason = "款号只对一个商品"
        if only["gmv"]:
            reason += f"（近 7 日 GMV {only['gmv']}）"
        return only["product_id"], reason, rows
    with_gmv = [row for row in rows if row["gmv"] and Decimal(row["gmv"]) > 0]
    if with_gmv:
        best = max(with_gmv, key=lambda row: (Decimal(row["gmv"]), row["product_id"]))
        return (best["product_id"],
                f"同款号 {len(rows)} 个商品，取近 7 日 GMV 最高（{best['gmv']} 元）", rows)
    recent = []
    for row in rows:
        hit = connection.execute(
            "SELECT MAX(created_at) AS at FROM video_assets WHERE product_id=?", (row["product_id"],)
        ).fetchone()
        if hit is not None and hit["at"]:
            recent.append((str(hit["at"]), row["product_id"]))
    if recent:
        pid = max(recent)[1]
        return pid, f"同款号 {len(rows)} 个商品都没有 GMV，取视频仓库里最近发过的那个", rows
    pid = min(row["product_id"] for row in rows)
    return pid, f"同款号 {len(rows)} 个商品都没有 GMV，也没有视频记录，取商品 ID 最小的那个", rows


# ---------------------------------------------------------------- 扫描与决策
def _window_start(day, lookback_days):
    base = datetime.fromisoformat(day).replace(tzinfo=CHINA_TZ)
    start = base - timedelta(days=max(1, int(lookback_days)) - 1)
    return start.timestamp()


def scan_files(dirs, day, lookback_days):
    """扫目录里的视频；只留「回溯窗口内产生」的（按文件 mtime，北京时间）。"""
    since = _window_start(day, lookback_days)
    files, problems = [], []
    for folder in dirs:
        try:
            result = localfiles.scan(folder, recursive=True, kind="video", limit=SCAN_LIMIT)
            if result.get("truncated"):
                problems.append(f"{folder}：视频超过 {result.get('limit')} 个，超过部分没扫到")
        except (localfiles.ScanError, OSError, ValueError) as error:
            problems.append(f"{folder}：{error}")
            continue
        for row in result["files"]:
            if row["mtime"] < since:
                continue
            files.append(dict(row, folder=folder))
    files.sort(key=lambda row: (row["mtime"], row["path"]))
    return files, problems


def newest_file(dirs):
    """这四个目录里最新的一条视频（不看时间窗），返回 {name, mtime, mtime_text, days_back}。

    用途：预览扫到 0 个时说清楚「不是坏了，是这段时间确实没有新片」——
    素材是运营当天陆续丢进来的，白天点预览本来就还没生成。
    """
    files, _problems = scan_files(dirs, "2000-01-01", 1)
    if not files:
        return None
    best = max(files, key=lambda row: (row["mtime"], row["path"]))
    return {"path": best["path"], "name": best["name"], "mtime": best["mtime"],
            "mtime_text": datetime.fromtimestamp(best["mtime"], CHINA_TZ).strftime("%m-%d %H:%M")}


def _already_processed(connection, path):
    row = connection.execute(
        "SELECT status, video_id, product_id, day FROM video_flywheel_files WHERE path=?",
        (path,)).fetchone()
    if row is None or str(row["status"]) in ("skip", "failed"):
        return None
    return row


def published_state(connection, path):
    """这个文件发过没有 → (kind, 说明)；没发过返回 ("", "")。

    kind：published（已发布，带作品号）/ queued（已排光合，等回执）。

    两处依据，取「更确定」的那个：
      · 视频飞轮记录 video_flywheel_files.status；
      · 视频仓库的光合坑位：video_assets.path → video_targets(target='guanghe').status。
    注意：页面预览会传 rescan=True（要重算款号/GMV 选哪个商品），但「发过没发过」不能因为
    rescan 就忘掉 —— 不然每扫一次，48 条已发布的又全部显示成「待发」。
    """
    ensure_tables(connection)
    record = connection.execute(
        "SELECT status, reason FROM video_flywheel_files WHERE path=?", (path,)).fetchone()
    kind, note = "", ""
    if record is not None:
        status = str(record["status"] or "")
        reason = str(record["reason"] or "")
        if status == "published":
            kind, note = "published", (reason if "作品" in reason else "已发布（光合已回写）")
        elif status == "queued":
            kind, note = "queued", "已发光合，等光合回执"
    target = None
    try:
        target = connection.execute(
            "SELECT t.status, t.message FROM video_assets a JOIN video_targets t"
            " ON t.video_id = a.video_id AND t.target='guanghe' WHERE a.path=?",
            (path,)).fetchone()
    except sqlite3.OperationalError:      # 还没建视频仓库的表（刚装的环境 / 单测）就当没发过
        target = None
    if target is not None:
        status = str(target["status"] or "")
        message = str(target["message"] or "")
        if status == "published":
            return "published", (message if "作品" in message else "已发布（光合已回写）")
        if status in ("submitted", "queued", "running"):
            note = note or "已发光合，等光合回执"
            kind = kind or "queued"
    return kind, note


def sync_catalog(connection, shop, *, force=False):
    """同步款号目录（聚水潭商品资料 + 生意参谋商品表）。失败不影响扫描，只记一条日志。"""
    try:
        return style_catalog.sync(connection, shop, force=force)
    except (style_catalog.StyleCatalogError, OSError, ValueError) as error:
        db.log(connection, shop, "local", "视频飞轮 · 同步款号目录", "警告",
               detail=f"{type(error).__name__}：{error}"[:300])
        return {"skipped": True, "error": str(error)[:200], "codes": 0, "products": 0,
                "titles": 0, "new_mappings": 0, "sycm_day": "", "synced_at": ""}


def plan(connection, shop, day, *, lookback_days=None, dirs=None, rescan=False):
    """只算不发：返回今天每个视频的判定（款号/商品 ID/GMV/是否补标题）。

    rescan=True（手动预览）时不因为「已经处理过」而跳过，方便核对；自动跑批用默认 False。
    """
    settings = policy(connection, shop)
    lookback = int(lookback_days or settings["lookback_days"])
    folders = _clean_dirs(dirs) if dirs is not None else settings["dirs"]
    # 款号映射（聚水潭商品资料）+ 商品标题（生意参谋）过期就同步一次：视频里一半款号
    # 原来匹配不到商品，靠这份目录补上（12 小时一次，文件没变就跳过，读 18MB CSV 也不贵）。
    catalog = sync_catalog(connection, shop)
    mapping = style_map(connection)
    totals, window = gmv_window(connection, shop, day, GMV_DAYS)
    files, problems = scan_files(folders, day, lookback)
    items = []
    for row in files:
        code = match_style_code(row["name"], mapping)
        record = {"path": row["path"], "name": row["name"], "folder": row["folder"],
                  "size": row["size"], "mtime": row["mtime"],
                  "mtime_text": datetime.fromtimestamp(row["mtime"], CHINA_TZ).strftime("%m-%d %H:%M"),
                  "style_code": code, "product_id": "", "gmv": "", "candidates": [],
                  "title": "", "has_title": False, "action": "skip", "reason": ""}
        if any(word in row["name"] for word in SKIP_NAME_WORDS):
            record["reason"] = "文件名含「" + next(word for word in SKIP_NAME_WORDS if word in row["name"]) + "」→ 不发光合（跳过）"
            items.append(record)
            continue
        if not code:
            guess = guess_style_code(row["name"])
            record["reason"] = (f"款号 {guess} 不在款号映射里（先补款号，忽略）" if guess
                                else "文件名里认不出款号（忽略）")
            items.append(record)
            continue
        ids = mapping.get(code, [])
        if not ids:
            record["reason"] = "款号没有对应商品（style_mappings 里没有）"
            items.append(record)
            continue
        product_id, reason, candidates = pick_product(connection, ids, totals)
        record.update(product_id=product_id, reason=reason, candidates=candidates,
                      gmv=next((candidate["gmv"] for candidate in candidates
                                if candidate["product_id"] == product_id), ""))
        title = copy_guard.product_title(product_id, shop, connection, fresh=True)
        record["title"] = title
        record["has_title"] = bool(title)
        # 发过没有 —— 这个跟 rescan 无关：rescan 只是「重算款号/GMV 挑哪个商品」，
        # 已经发过的（或已排光合等回执的）一律标出来，不能再当「待发」。
        state, state_note = published_state(connection, row["path"])
        if state == "published":
            record["action"] = "skip"
            record["reason"] = state_note or "已发布"
            record["published"] = True
            items.append(record)
            continue
        if state == "queued":
            record["action"] = "skip"
            record["reason"] = state_note or "已发光合，等光合回执"
            record["pending"] = True
            items.append(record)
            continue
        previous = None if rescan else _already_processed(connection, row["path"])
        if previous is not None:
            record["reason"] = f"已处理过（{previous['status']}，商品 {previous['product_id']}）"
            items.append(record)
            continue
        if not title:
            record["reason"] = reason + "；**商品缺标题**：文案用通用稿，照发"
        record["action"] = "publish"
        items.append(record)
    # 2026-12-29：每日 80 条上限。先扣掉今天已经排队/已发布/已填的（video_flywheel_files.day=今天），
    # 剩余名额给本次的 publish 候选，按近 7 日 GMV（销售）降序取前 N，超出部分标 skip。
    daily_limit = int(db.get_setting(connection, "video_flywheel_daily_limit", DAILY_LIMIT) or DAILY_LIMIT)
    already = connection.execute(
        "SELECT COUNT(*) FROM video_flywheel_files WHERE shop_id=? AND day=?"
        " AND status IN ('queued','published','checked')", (shop, day)).fetchone()[0]
    waiting = [item for item in items if item["action"] == "publish"]
    room = max(0, daily_limit - int(already))
    capped = 0

    def _sales(item):
        try:
            return float(item.get("gmv") or 0)
        except (TypeError, ValueError):
            return 0.0

    if len(waiting) > room:
        waiting.sort(key=lambda item: (-_sales(item), item.get("mtime") or 0, item.get("path") or ""))
        for rank, item in enumerate(waiting[room:], start=room + 1):
            item["action"] = "skip"
            item["reason"] = (f"超出每日 {daily_limit} 条上限：按近7日GMV降序第 {rank} 名"
                              f"（{item.get('gmv') or '0'} 元）")
            capped += 1
    newest = newest_file(folders) if not files else None
    if newest is not None:
        # 扫到 0 个时给一条能照着做的提示：最新那条是什么时候的、回溯几天才扫得到
        days_back = (date.fromisoformat(day)
                     - datetime.fromtimestamp(newest["mtime"], CHINA_TZ).date()).days + 1
        newest = dict(newest, days_back=max(1, days_back))
    summary = {
        "shop": shop, "day": day, "lookback_days": lookback, "dirs": folders,
        "scanned": len(files), "problems": problems,
        "matched": sum(1 for item in items if item["action"] == "publish"),
        "skipped": sum(1 for item in items if item["action"] != "publish"),
        "no_title": sum(1 for item in items if item["action"] == "publish" and not item["has_title"]),
        "published": sum(1 for item in items if item.get("published")),
        "pending": sum(1 for item in items if item.get("pending")),
        "capped": capped, "daily_limit": daily_limit, "daily_used": int(already),
        "daily_room": room,
        "gmv_window": window,
        "newest": newest,
        "catalog": catalog,
        "files": items,
    }
    return summary


def _window_days_for(paths, day):
    """勾选的文件最老是几天前的 —— 保证它们一定落在扫描窗口里。

    2026-12-19 踩过：页面点「看最近 7 天」预览出 49 条，重画把输入框刷回 1 天，
    再点「发布勾选」服务端按 1 天扫 → 一条都不在窗口里 → 看着像没反应。
    服务端这边兜一层：只要你点了名要发哪几个文件，窗口至少得把它们盖住。
    """
    if not paths:
        return 1
    oldest = None
    for path in paths:
        try:
            stamp = Path(str(path)).stat().st_mtime
        except OSError:
            continue
        day_of = datetime.fromtimestamp(stamp, CHINA_TZ).date()
        if oldest is None or day_of < oldest:
            oldest = day_of
    if oldest is None:
        return 1
    return max(1, (date.fromisoformat(day) - oldest).days + 1)


def run(connection, shop, day, *, dry_run=True, lookback_days=None, dirs=None, rescan=False,
        automatic=False, paths=None):
    """扫一遍并把匹配到的视频登记进视频仓库，然后排队发光合（dry_run=只填不发）。

    paths：只发这几个文件（页面勾选后传进来）。不给就是能发的全发。
    """
    wanted = {str(item) for item in (paths or []) if str(item or "").strip()}
    lookback = int(lookback_days or policy(connection, shop)["lookback_days"])
    if wanted:
        lookback = max(lookback, _window_days_for(wanted, day))
    summary = plan(connection, shop, day, lookback_days=lookback, dirs=dirs, rescan=rescan)
    if wanted:
        for item in summary["files"]:
            if item["action"] == "publish" and item["path"] not in wanted:
                item["action"] = "skip"
                item["reason"] = "没勾选，本次不发"
        summary["matched"] = sum(1 for item in summary["files"] if item["action"] == "publish")
        summary["skipped"] = sum(1 for item in summary["files"] if item["action"] != "publish")
    selected = [item for item in summary["files"] if item["action"] == "publish"]
    batch_id = ""
    if selected:
        stamp = datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M")
        batch_id = videos.create_batch(
            connection, shop_id=shop, source="video_flywheel",
            name=f"视频飞轮 · {stamp} · {'自动' if automatic else '手动'}",
            note=(f"业务日 {day}｜{len(selected)} 条｜"
                  + ("只填不发" if dry_run else "发光合")))
    queued, failed = [], []
    for item in summary["files"]:
        if item["action"] != "publish":
            continue
        path = item["path"]
        try:
            imported = videos.import_local(
                connection, [{"path": path, "product_id": item["product_id"]}], shop_id=shop,
                source="video_flywheel", batch_id=batch_id)
        except Exception as error:  # noqa: BLE001 - 单个文件坏了不能拖垮整批
            failed.append({"path": path, "reason": f"导入失败：{error}"})
            _record_file(connection, shop, day, item, "", "failed", f"导入失败：{error}")
            continue
        if not imported["imported"]:
            reason = (imported["skipped"] or [{}])[0].get("reason", "导入被跳过")
            failed.append({"path": path, "reason": reason})
            _record_file(connection, shop, day, item, "", "skip", reason)
            continue
        video_id = imported["imported"][0]["video_id"]
        # 之前「本地导入」进来的同一个文件也标成视频飞轮：视频仓库能按来源筛出这批
        connection.execute(
            "UPDATE video_assets SET source='video_flywheel' WHERE path=? AND source='local_import'",
            (path,))
        try:
            # videos.publish 自己会 BEGIN IMMEDIATE：先提交上面的登记事务，不然报
            # 「cannot start a transaction within a transaction」
            connection.commit()
            published = videos.publish(connection, video_id, ["guanghe"], dry_run=bool(dry_run))
        except Exception as error:  # noqa: BLE001
            failed.append({"path": path, "reason": f"发光合失败：{error}"})
            _record_file(connection, shop, day, item, video_id, "failed", f"发光合失败：{error}")
            continue
        if published["queued"]:
            status = "queued" if not dry_run else "checked"
            queued.append({"path": path, "video_id": video_id, "product_id": item["product_id"],
                           "style_code": item["style_code"], "gmv": item["gmv"],
                           "title": imported["imported"][0].get("title", ""),
                           "has_title": item["has_title"], "copy_from": item["reason"]})
            _record_file(connection, shop, day, item, video_id, status, item["reason"])
        else:
            reason = (published["skipped"] or [{}])[0].get("reason", "没排队")
            failed.append({"path": path, "reason": reason})
            _record_file(connection, shop, day, item, video_id, "skip", reason)
            # 同时把这一行在结果里改成「跳过 + 原因」：文案被拦的条目要能在页面上看到，
            # 才好点「按商品标题重写被拦文案」
            for entry in summary["files"]:
                if entry["path"] == path:
                    entry["action"] = "skip"
                    entry["reason"] = reason
                    break
    summary["matched"] = sum(1 for item in summary["files"] if item["action"] == "publish")
    summary["skipped"] = sum(1 for item in summary["files"] if item["action"] != "publish")
    summary["queued"] = queued
    summary["failed"] = failed
    summary["dry_run"] = bool(dry_run)
    if batch_id and not connection.execute(
            "SELECT 1 FROM video_assets WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone():
        connection.execute("DELETE FROM video_batches WHERE batch_id=?", (batch_id,))
        batch_id = ""
    summary["batch_id"] = batch_id
    _record_run(connection, shop, day, summary, manual=not automatic, batch_id=batch_id)
    db.log(connection, shop, "local", "视频飞轮 · 扫目录发光合", "完成" if not failed else "部分失败",
           detail=(f"业务日 {day}｜扫到 {summary['scanned']} 个视频｜匹配 {summary['matched']} 个｜"
                   f"{'只填不发' if dry_run else '已发光合'} {len(queued)} 条｜跳过 {summary['skipped']}｜"
                   f"失败 {len(failed)}｜缺标题 {summary['no_title']}｜{'自动' if automatic else '手动'}"
                   + (f"｜超每日{summary.get('daily_limit')}条上限跳过 {summary.get('capped', 0)} 条" if summary.get('capped') else "")))
    if summary["no_title"]:
        db.alert(connection, "warning", "video_flywheel_title_missing",
                 f"视频飞轮：{summary['no_title']} 条视频对应的商品缺标题，已用通用文案照发"
                 f"（先补标题能提升文案匹配度）")
    if failed:
        db.alert(connection, "warning", "video_flywheel_failed",
                 f"视频飞轮：{len(failed)} 条没发出去（" + "；".join(
                     f"{Path(row['path']).name[:24]}→{row['reason'][:40]}" for row in failed[:3]) + "）")
    return summary


def rewrite_copy(connection, shop, paths=None):
    """按商品标题重写视频文案（文案面料/品类检查过不去的那些条）。

    被拦的典型原因：视频文案是素材大师「看图写话」写的（比如标题写「羊羔毛」而商品是「仿羊羔毛」），
    页面提示「可以点『按商品标题重写文案』」，这里就是那个按钮：
      用商品标题的画像重写 3 套，挑一套过得了 copy_guard 的写回 video_assets，
      再把飞轮记录标成「可再发」，下次点发布就会带上新文案。
    """
    from . import copy_writer, scene_planner

    ensure_tables(connection)
    wanted = [str(item) for item in (paths or []) if str(item or "").strip()]
    rows = connection.execute(
        "SELECT path, product_id, status, reason FROM video_flywheel_files"
        " ORDER BY updated_at DESC").fetchall()
    targets = [row for row in rows if row["product_id"]
               and "文案" in str(row["reason"] or "")
               and (not wanted or row["path"] in wanted)]
    rewritten, skipped = [], []
    for row in targets:
        path, product_id = row["path"], str(row["product_id"])
        title = copy_guard.product_title(product_id, shop, connection, fresh=True)
        if not title:
            skipped.append({"path": path, "reason": "商品没有标题，先用聚水潭/生意参谋补标题"})
            continue
        asset = connection.execute("SELECT video_id FROM video_assets WHERE path=?",
                                   (path,)).fetchone()
        if asset is None:
            skipped.append({"path": path, "reason": "视频还没登记进视频仓库"})
            continue
        profile = scene_planner.profile_from_title(title)
        variants = copy_writer.write(profile, [], 6, seed=f"video-flywheel|{product_id}|{path}")
        picked = None
        for variant in variants:
            if not copy_guard.problems(title, variant["title"], variant["body"], variant["topics"]):
                picked = variant
                break
        if picked is None:
            skipped.append({"path": path, "reason": "重写后仍过不了文案检查"})
            continue
        connection.execute(
            "UPDATE video_assets SET title=?, caption=?, topics=? WHERE video_id=?",
            (picked["title"][:60], picked["body"][:1000],
             json.dumps(picked["topics"], ensure_ascii=False), asset["video_id"]))
        connection.execute(
            "UPDATE video_flywheel_files SET reason=?, updated_at=? WHERE path=?",
            ("文案已按商品标题重写，重新发布即可", db.now(), path))
        rewritten.append({"path": path, "title": picked["title"]})
    if rewritten:
        db.log(connection, shop, "local", "视频飞轮 · 按商品标题重写文案", "完成",
               detail=f"重写 {len(rewritten)} 条｜跳过 {len(skipped)} 条")
    return {"rewritten": rewritten, "skipped": skipped}


def mark_published(connection, video_id, published, receipt=""):
    """光合结果回写到飞轮记录：排队态 → 已发布 / 失败（带作品号）。

    调用方是 engine.finish_content_publish（视频仓库里本地导入的视频走那条回执）。
    """
    ensure_tables(connection)
    row = connection.execute("SELECT path, status FROM video_flywheel_files WHERE video_id=?",
                             (str(video_id or ""),)).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT f.path, f.status FROM video_flywheel_files f JOIN video_assets a"
            " ON a.path=f.path WHERE a.video_id=?", (str(video_id or ""),)).fetchone()
    if row is None:
        return False
    status = "published" if published else "failed"
    connection.execute(
        "UPDATE video_flywheel_files SET status=?, reason=?, updated_at=? WHERE path=?",
        (status, (f"{receipt}" if receipt else ("光合已发布" if published else "光合发布失败"))[:300],
         db.now(), row["path"]))
    return True


def _record_file(connection, shop, day, item, video_id, status, reason):
    connection.execute(
        "INSERT INTO video_flywheel_files (path, shop_id, day, file_name, style_code, product_id,"
        " gmv, candidates, video_id, status, reason, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(path) DO UPDATE SET"
        " day=excluded.day, style_code=excluded.style_code, product_id=excluded.product_id,"
        " gmv=excluded.gmv, candidates=excluded.candidates, video_id=excluded.video_id,"
        " status=excluded.status, reason=excluded.reason, updated_at=excluded.updated_at",
        (item["path"], shop, day, item["name"], item["style_code"], item["product_id"],
         item["gmv"], json.dumps(item.get("candidates") or [], ensure_ascii=False), video_id,
         status, str(reason or "")[:300], db.now(), db.now()))


def _record_run(connection, shop, day, summary, *, manual=False, batch_id=""):
    connection.execute(
        "INSERT INTO video_flywheel_runs (shop_id, day, ran_at, scanned, matched, queued, skipped,"
        " manual, batch_id, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(shop_id, day) DO UPDATE SET"
        " ran_at=excluded.ran_at, scanned=excluded.scanned, matched=excluded.matched,"
        " queued=excluded.queued, skipped=excluded.skipped, manual=excluded.manual,"
        " batch_id=excluded.batch_id, detail=excluded.detail",
        (shop, day, db.now(), int(summary["scanned"]), int(summary["matched"]),
         len(summary.get("queued") or []), int(summary["skipped"]) + len(summary.get("failed") or []),
         1 if manual else 0, str(batch_id or ""),
         ("只填不发" if summary.get("dry_run") else "已发光合")
         + ("｜手动" if manual else "｜自动")
         + f"｜缺标题 {summary.get('no_title', 0)}"
         + (f"｜超每日{summary.get('daily_limit')}条上限 {summary.get('capped', 0)} 条" if summary.get("capped") else "")
         + (f"｜目录问题 {len(summary['problems'])}" if summary.get("problems") else "")))


# ---------------------------------------------------------------- 定时
def due(connection, shop, now=None):
    """到点了吗：到点之后还没**自动**跑过（手动点的「立即跑一次」不占名额）。"""
    settings = policy(connection, shop)
    if not settings["auto"]:
        return False
    current = now or datetime.now(CHINA_TZ)
    target = _minutes(settings["at_time"], _minutes(DEFAULT_TIME))
    if current.hour * 60 + current.minute < target:
        return False
    ensure_tables(connection)
    day = current.date().isoformat()
    row = connection.execute(
        "SELECT ran_at FROM video_flywheel_runs WHERE shop_id=? AND day=? AND manual=0",
        (shop, day)).fetchone()
    return row is None


def tick():
    """调度线程调它：每天到点跑一次（没跑过就补跑）。"""
    global _next_tick
    if time.monotonic() < _next_tick:
        return False
    _next_tick = time.monotonic() + 60
    moved = False
    with db.connect() as connection:
        ensure_tables(connection)
        shops = [row["shop_id"] for row in connection.execute(
            "SELECT shop_id FROM video_flywheel_policy WHERE auto=1")]
        # 款号目录（聚水潭商品资料 + 生意参谋商品表）每天也跟着刷一次：运营改了款号/上了新品
        # 不用手动点，12 小时一次，文件没变直接跳过。
        for shop in [row["shop_id"] for row in connection.execute("SELECT shop_id FROM shops")]:
            try:
                sync_catalog(connection, shop)   # 失败会在 sync_catalog 里记日志，不影响跑批
            except Exception:  # noqa: BLE001
                pass
    for shop in shops:
        try:
            with db.connect() as connection:
                ensure_tables(connection)
                if not due(connection, shop):
                    continue
                settings = policy(connection, shop)
                run(connection, shop, business_day(), dry_run=bool(settings["dry_run"]),
                    automatic=True)
                moved = True
        except Exception as error:  # noqa: BLE001 - 飞轮出错不能拖垮调度线程
            with db.connect() as connection:
                db.log(connection, shop, "local", "视频飞轮 · 自动跑批", "失败",
                       detail=f"{type(error).__name__}：{error}"[:300])
                db.alert(connection, "error", "video_flywheel_error",
                         f"视频飞轮自动跑批失败：{type(error).__name__}：{error}"[:300])
    return moved


# ---------------------------------------------------------------- 看板状态
def status(connection, shop):
    ensure_tables(connection)
    day = business_day()
    settings = policy(connection, shop)
    run_row = connection.execute(
        "SELECT * FROM video_flywheel_runs WHERE shop_id=? AND day=?", (shop, day)).fetchone()
    auto_row = connection.execute(
        "SELECT ran_at FROM video_flywheel_runs WHERE shop_id=? AND day=? AND manual=0",
        (shop, day)).fetchone()
    latest_gmv = connection.execute(
        "SELECT MAX(day) FROM flywheel_gmv WHERE shop_id=?", (shop,)).fetchone()[0]
    files = [dict(row) for row in connection.execute(
        "SELECT path, file_name, style_code, product_id, gmv, status, reason, day, updated_at"
        " FROM video_flywheel_files ORDER BY updated_at DESC LIMIT 50")]
    return {
        "shop": shop, "day": day, "policy": settings,
        "next_run_at": settings["at_time"],
        "latest_gmv_day": latest_gmv or "",
        "catalog": style_catalog.status(connection, shop),
        "ran_today": run_row is not None,
        "auto_ran_today": auto_row is not None,
        "run": dict(run_row) if run_row is not None else None,
        "recent": files,
        "counts": {
            "queued": sum(1 for row in files if row["status"] == "queued"),
            "published": sum(1 for row in files if row["status"] == "published"),
            "checked": sum(1 for row in files if row["status"] == "checked"),
            "failed": sum(1 for row in files if row["status"] == "failed"),
            "skip": sum(1 for row in files if row["status"] == "skip"),
        },
    }
