"""买家秀 · 中台侧编排（状态机 / 幂等 / 点数差额记账 / 流水线调度）。

设计取向（照搬素材大师里验证过的语义，但落在中台）：
- 一单固定 4 张，**不重试已建单的篇**：建单成功就落 task_id，重跑只轮询不重建（防重复扣点）。
- 幂等键 `req_id = run:pid:p{序号}:a{第几次}` 透传给后端 client_request_id。
- 点数**差额记账**：先按建单回执记一笔，出图完成用服务端 charged_points 覆盖；失败归零。
- 场景与文案按商品做一次，4 篇共用（场景逐篇不同，文案逐篇取不同 variant）。
- 20 分钟没出图 → 该篇标 unconfirmed，不再重建、不换号重下。

对外接口（engine.tick 每轮调用 tick()）：
  create_run(connection, shop_id, product_inputs, count, style, publish_mode, prompts, mode)
  tick(connection)           推进所有 running 状态的 run
  run_state(connection, run_id)
  review(connection, run_id, action, selected, picks)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import workflow as flow
from . import buyershow_client as client
from . import const
from . import db
from . import jimeng_image

CONCURRENCY = 3                # 同时在飞最多 3 单（与素材大师一致）
POLL_INTERVAL = 3              # 秒
TASK_TIMEOUT_MIN = 20          # 单篇出图超时
COLLECT_COOLDOWN_MIN = 15      # 同一商品 15 分钟内不重复派「采集商品素材」
MISSING_IMAGE_HINT = "没有主图"
UNUSABLE_REFERENCE_HINT = "已采集主图，但未找到能看清完整商品的参考图"
MAX_COUNT = 20
MAX_PRODUCTS = 200
ASPECT = "3:4"
LOGGER = logging.getLogger(__name__)
COPY_WORKERS = 4
COPY_TITLE_LIMIT = 20
# 素材大师文案的等待预算（秒，可在设置里改 `buyershow_copy_wait`）。2026-12-18 任务书 §4：
# 线上实测同一接口 15 秒常拿不到完整 3 套（1106735834470 要 31.8 秒），所以默认放到 45 秒；
# 到点没回就用本地稿补齐缺的那几套，不阻塞调度线程。
COPY_WAIT_DEFAULT = 45
COPY_WAIT_RANGE = (10, 180)
COPY_DEDUPE_DAYS = 30
_COPY_POOL = ThreadPoolExecutor(max_workers=COPY_WORKERS, thread_name_prefix="buyershow-copy")
# 仅编排线程读写这些表。文案线程只发 HTTP，不连接数据库。
_COPY_JOBS = {}
_COPY_EXPIRED = set()

# 即梦可选的图像模型（`dreamina-canvas model ls --type image` 实测可用）
JIMENG_MODELS = [
    ("seedream_4.7", "Seedream 4.7（默认）"),
    ("seedream_4.5", "Seedream 4.5"),
    ("high_aes_general_v50_flash", "Seedream 5.0 Flash"),
    ("jimeng_smart_image_v1", "即梦 ImageMax 1.0"),
    ("jm_image_model_lib_26_s", "图片模型 2.6 Pro"),
    ("jm_image_model_lib_26_f", "图片模型 2.6 Flash"),
    ("jm_image_model_lib_s", "图片模型 2.5 Pro"),
    ("jm_image_model_lib_f", "图片模型 2.5 Flash"),
    ("jm_image_model_oa_it", "图片模型 2"),
    ("jm_image_model_yc_mj82", "图片美学模型 V8.2"),
    ("jm_image_model_gg_bp_21", "图片模型 N-2.1"),
    ("jm_image_model_gg_bp", "图片模型 N-Pro"),
    ("jm_image_model_anycook", "Anycook 1.0"),
]
GEN_RATIOS = ["3:4", "1:1", "4:3", "9:16", "2:3", "16:9"]
GEN_RESOLUTIONS = ["1K", "2K", "4K"]


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _ts(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _retry_locked(action, attempts=8, base=0.4):
    """写库撞上 database is locked 就退避重试：图已经生成了，不能因为写锁丢一篇。"""
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except sqlite3.OperationalError as error:
            if "locked" not in str(error).lower() or attempt == attempts:
                raise
            time.sleep(base * attempt)


def _publish_url(origin, key):
    """上传图片空间时给扩展的取图地址。

    - 平台后端产的图（OSS key）→ 后端 `/api/image/<key>?raw=1`；
    - 即梦产的图（`local:` 前缀）→ 中台同源代理，扩展在千牛页面里 fetch 它。
    """
    if str(key).startswith("local:"):
        from urllib.parse import quote
        base = os.environ.get("CONTENTOPS_BASE", "http://127.0.0.1:18765").rstrip("/")
        return f"{base}/api/buyershow/image?key={quote(str(key), safe='')}"
    return client.image_url(origin, key) + "?raw=1"


def ensure_tables(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS buyershow_runs (
            run_id TEXT PRIMARY KEY,
            shop_id TEXT, status TEXT, mode TEXT, style TEXT, publish_mode TEXT,
            count INTEGER, aspect_ratio TEXT, unit_points INTEGER,
            prompts TEXT, product_ids TEXT, points INTEGER DEFAULT 0,
            error TEXT DEFAULT '', review_of TEXT DEFAULT '',
            provider TEXT DEFAULT 'platform',
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS buyershow_items (
            run_id TEXT, product_id TEXT, input_oss_key TEXT,
            image_provided INTEGER DEFAULT 0,
            scenes TEXT, product_meta TEXT, copies TEXT,
            error TEXT DEFAULT '', updated_at TEXT,
            PRIMARY KEY (run_id, product_id)
        );
        CREATE TABLE IF NOT EXISTS buyershow_posts (
            run_id TEXT, product_id TEXT, idx INTEGER,
            req_id TEXT, task_id TEXT, status TEXT, attempts INTEGER DEFAULT 1,
            image_keys TEXT, points INTEGER DEFAULT 0, charged INTEGER DEFAULT 0,
            title TEXT DEFAULT '', body TEXT DEFAULT '', topics TEXT,
            publish TEXT DEFAULT 'pending', pick TEXT, error TEXT DEFAULT '',
            next_at TEXT, created_at TEXT, updated_at TEXT,
            PRIMARY KEY (run_id, product_id, idx)
        );
        CREATE INDEX IF NOT EXISTS idx_buyershow_posts_status
            ON buyershow_posts (run_id, status);
    """)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(buyershow_posts)")}
    for name in ("space_keyword", "space_rpa", "space_state", "submitted_at", "archive_dir",
                 "video_key", "video_status", "video_prompt", "video_archive_dir",
                 "guanghe_work_id", "guanghe_work_status", "guanghe_checked_at",
                 "soutui_status", "soutui_at", "soutui_detail", "soutui_content_id", "regen_plan", "image_revision",
                 # 原样存下发出去的出图提示词：以后核对"这张图是哪句 prompt 出的"不用再猜代码
                 "image_prompt",
                 # 搜推自动处理（去掉劣质图重发 / 重出坏图后重发 / 失败重发）的进度，JSON
                 "auto_fix", "soutui_sources",
                 # 「标记为不再处理（归档）」的时间：归档的篇不再计入看板「需要人工处理」，
                 # 也不出现在跨批次找篇的各类列表里（只在「已归档」那一档能看到）
                 "archived_at",
                 # 这一篇分配到的人物设定（cn / eu）与参考图角色：任务书 §3，同一篇 4 张和补图复用
                 "persona"):
        if name not in columns:
            connection.execute(f"ALTER TABLE buyershow_posts ADD COLUMN {name} TEXT DEFAULT ''")
    # 看板轮询只需状态与日期。索引须在补齐旧库列之后创建，避免反复扫描含图片、文案的大行。
    connection.execute("CREATE INDEX IF NOT EXISTS bs_board ON buyershow_posts"
                       "(status,publish,soutui_status,archived_at,created_at,updated_at,guanghe_work_id)")
    connection.execute("CREATE INDEX IF NOT EXISTS bs_recent ON buyershow_posts"
                       "(updated_at,status,publish,soutui_status,soutui_at,guanghe_work_id)")
    connection.execute("CREATE INDEX IF NOT EXISTS bs_soutui ON buyershow_posts(soutui_status,soutui_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS bs_guanghe ON buyershow_posts"
                       "(guanghe_work_id,guanghe_work_status,publish,status)")
    run_columns = {row["name"] for row in connection.execute("PRAGMA table_info(buyershow_runs)")}
    if "provider" not in run_columns:
        connection.execute("ALTER TABLE buyershow_runs ADD COLUMN provider TEXT DEFAULT 'platform'")
    if "counts" not in run_columns:
        # 每个商品各自的套数（JSON：{"商品ID": 篇数}）。空 / 没这个键 = 用 run.count 这个默认套数。
        # 2026-12-18 需求：以前整批只有一个套数，现在「不同商品ID 可以配不同套数」。
        connection.execute("ALTER TABLE buyershow_runs ADD COLUMN counts TEXT DEFAULT ''")
    item_columns = {row["name"] for row in connection.execute("PRAGMA table_info(buyershow_items)")}
    if "image_provided" not in item_columns:
        connection.execute("ALTER TABLE buyershow_items ADD COLUMN image_provided INTEGER DEFAULT 0")
    if "copy_meta" not in item_columns:
        # 文案来源/耗时/候选数/兜底原因/核心卖点/去重结果（JSON）：任务书 §4 要求能追清楚
        connection.execute("ALTER TABLE buyershow_items ADD COLUMN copy_meta TEXT DEFAULT ''")
    if "reference" not in item_columns:
        # 批次首次准备好参考图时锁定的 A / B / 同色备选（JSON）：任务书 §2
        connection.execute("ALTER TABLE buyershow_items ADD COLUMN reference TEXT DEFAULT ''")


def soutui_detail(status, payload, result):
    """只存买家秀展示所需的信息。旧执行端的 index 包含预览、商品等图片，不能当原图号。"""
    if status not in ("failed", "slot_full", "selfcheck"):
        return ""
    facts = result.get("facts") or {}
    quality = facts.get("quality") or {}
    flags = [item for item in quality.get("flagged") or [] if isinstance(item, dict)]
    message = str(result.get("message") or "").strip()
    hits = " ".join(str(hit) for hit in quality.get("textHits") or [])
    labels = [str(item.get("text") or "") for item in flags]
    evidence = " ".join([*labels, hits, message])
    if re.search(r"疑似\s*劣质\s*AI", evidence, re.I):
        label = "疑似劣质 AI"
    else:
        label = next((text[:40] for text in labels if text), "")
    images = {}
    if flags or hits or label:
        label = label or "图片质量异常"
        numbers = payload.get("image_numbers") or []
        total = quality.get("total")
        basis = quality.get("indexBasis")
        drawer = []
        for item in flags:
            index = item.get("index")
            if type(index) is not int or type(total) is not int or not 1 <= index <= total:
                continue
            if basis == "drawer":
                drawer.append(index)
            elif basis == "upload" and total == len(numbers) and type(numbers[index - 1]) is int:
                text = str(item.get("text") or label)[:40]
                images[numbers[index - 1]] = label if text.startswith("疑似劣质") else text
        if images:
            reason = "；".join(
                "第 " + "、".join(str(i) for i in sorted(images) if images[i] == text) + " 张" + text
                for text in dict.fromkeys(images.values()))
        elif drawer:
            positions = "、".join(map(str, sorted(set(drawer))))
            reason = f"发布页第 {positions} 张{label}（未匹配原图）"
        else:
            reason = f"{label}（未定位到具体图片）"
        if status == "slot_full":
            reason = "坑位已满，" + reason
    elif status == "selfcheck" and result.get("state") == "ok":
        return ""
    else:
        reason = message.replace("搜推素材发视频出错：", "").removeprefix("搜推素材：")
        steps = [s for s in facts.get("steps") or [] if isinstance(s, dict) and s.get("ok") is False]
        if any("Another debugger is already attached" in str(s.get("detail")) for s in steps):
            reason = "浏览器调试通道被占用，未能连接搜推发布页"
        elif not reason and steps:
            reason = str(steps[-1].get("detail") or steps[-1].get("name") or "")
        reason = reason or str(result.get("error_type") or "回执未提供失败原因")
    return json.dumps({"reason": reason[:300], "images": images}, ensure_ascii=False)


def resolve_main_image(product_id, shop_id, *, reject_unusable=False, legacy=False):
    """为生图选择已采集的参考主图。返回原图 URL 或本地路径。"""
    try:
        import workflow as flow  # 延迟导入，避免与 engine 循环依赖
    except Exception:  # noqa: BLE001
        return ""
    options = {} if legacy else {"all_main_images": True}
    try:
        materials = flow.load_browser_materials(str(product_id), str(shop_id), **options) or {}
    except Exception:  # noqa: BLE001
        return ""
    images = materials.get("images") or []
    if not images:
        # 默认店铺是 local，但素材可能采在别的店铺目录下：扫一遍同商品的所有店铺
        try:
            base = flow.DATA / "browser-materials"
            folders = sorted(base.iterdir()) if base.is_dir() else []
            for folder in folders:
                if not folder.is_dir() or folder.name == str(shop_id):
                    continue
                candidate = flow.load_browser_materials(str(product_id), folder.name, **options) or {}
                if candidate.get("images"):
                    materials = candidate
                    images = candidate["images"]
                    break
        except Exception:  # noqa: BLE001
            pass
    if not images:
        return ""
    if legacy:
        from . import image_clean
        first = image_clean.pick_reference(images) or image_clean.pick_cleanest(images) or images[0]
    else:
        from . import generation_reference
        first = generation_reference.choose(images)
        if first is None:
            if reject_unusable:
                raise client.PlatformError(UNUSABLE_REFERENCE_HINT, code="UNUSABLE_MAIN_IMAGE")
            return ""
    references = materials.get("browser_references") or {}
    return str(references.get(str(first)) or first)


def reference_mode(connection) -> str:
    """参考图喂法（2026-12-19 运营定调）：

    dual   —— **默认**：白底商品图 A（锁商品细节）+ 模特图 B（锁人物）两张一起传，
              提示词里明确「A 只管商品、B 只管人物」，场景/风格/镜头/动作由文字决定；
              没有合格 B 时退化成只传 A。
    product —— 只传白底图 A（旧行为，人物靠提示词生成）。
    旧值 model 一律按 dual 处理（单传模特图会把商品画改：1085102977848 的 P0）。
    """
    value = str(db.get_setting(connection, "buyershow_reference_mode", "dual") or "dual")
    value = value.strip().lower()
    if value == "product":
        return "product"
    return "dual"


def persona_weights(connection) -> list[tuple[str, int]]:
    """无 B 时的人物设定权重，形如 "cn:70,eu:30"（只统计实际分配到的设定）。"""
    raw = str(db.get_setting(connection, "buyershow_persona_style", "cn:70,eu:30") or "")
    rows = []
    for part in raw.replace("，", ",").split(","):
        name, _, weight = part.strip().partition(":")
        name = name.strip().lower()
        if name not in ("cn", "eu"):
            continue
        try:
            value = max(0, int(weight or 0))
        except ValueError:
            value = 0
        if value:
            rows.append((name, value))
    return rows or [("cn", 100)]


def persona_of(connection, run_id, product_id, idx) -> str:
    """给这一篇定人物设定：按权重、按 run|product|idx 稳定散列，同一篇 4 张和补图都一样。"""
    weights = persona_weights(connection)
    total = sum(weight for _name, weight in weights)
    seed = hashlib.sha256(f"{run_id}|{product_id}|{idx}".encode("utf-8")).hexdigest()
    point = int(seed[:8], 16) % total
    acc = 0
    for name, weight in weights:
        acc += weight
        if point < acc:
            return name
    return weights[-1][0]


def lock_reference(connection, run_id, product_id, shop_id, *, refresh=False):
    """批次商品首次准备好参考图时锁定 A / B / 同色备选，之后首出、整篇重出、补图都用这一份。

    存的是原图位置 + 文件摘要 + 颜色依据 + 选中原因（不放会过期的临时 URL）。
    已经锁过就不再重选；旧批次没有这个字段时返回 None，调用方按老逻辑走。
    """
    from . import generation_reference

    row = connection.execute(
        "SELECT reference FROM buyershow_items WHERE run_id=? AND product_id=?",
        (run_id, str(product_id))).fetchone()
    if row is not None and not refresh:
        try:
            locked = json.loads(row["reference"] or "{}")
        except (TypeError, ValueError):
            locked = {}
        if locked.get("a"):
            return locked
    try:
        import workflow as flow
        materials = flow.load_browser_materials(str(product_id), str(shop_id), all_main_images=True) or {}
    except Exception:  # noqa: BLE001 - 采不到素材就按老路子选图
        return None
    images = list(materials.get("images") or [])[:10]
    if not images:
        return None
    references = materials.get("browser_references") or {}
    pair = generation_reference.choose_pair(images)
    if not pair.get("a"):
        return None
    for entry in [pair["a"], pair.get("b"), *(pair.get("alternates") or [])]:
        if not entry:
            continue
        # images 里是本地已下载的主图；browser_references 是 本地路径 → 原始 URL
        entry["local"] = str(entry.get("path") or "")
        entry["url"] = str(references.get(entry.get("path")) or "")
    locked = dict(pair, source="browser_materials", scope="主图最多 10 张", locked_at=_now())
    connection.execute(
        "UPDATE buyershow_items SET reference=?, updated_at=? WHERE run_id=? AND product_id=?",
        (json.dumps(locked, ensure_ascii=False), _now(), run_id, str(product_id)))
    return locked


def _item_reference(item_row):
    try:
        locked = json.loads((item_row["reference"] if item_row is not None else "") or "{}")
    except (TypeError, ValueError, IndexError):
        return {}
    return locked if isinstance(locked, dict) and locked.get("a") else {}


def provider_of(connection):
    """生图通道：platform（原后端）| jimeng（即梦图生图）。"""
    value = str(db.get_setting(connection, "buyershow_provider", "platform") or "platform")
    return "jimeng" if value.strip().lower() == "jimeng" else "platform"


def text_provider_of(connection):
    """保留原文本设置作为场景开关。"""
    value = db.get_setting(connection, "buyershow_text_provider", "local")
    return "beicai" if str(value).strip().lower() == "beicai" else "local"


def copy_provider_of(connection):
    value = db.get_setting(connection, "buyershow_copy_provider", "beicai")
    return "local" if str(value).strip().lower() == "local" else "beicai"


def _product_title(product_id, shop_id=""):
    """取商品标题做画像来源：素材库 → 任务表 → 兜底空。带质量校验（素材库可能存成「用户评价·100+」）。"""
    from . import scene_planner

    def _looks_like_product(text):
        return bool(text) and scene_planner.title_ok(text)

    try:
        materials = flow.load_browser_materials(str(product_id), str(shop_id or const.DEFAULT_SHOP)) or {}
        title = str(materials.get("title") or "").strip()
        if _looks_like_product(title):
            return title
    except Exception:  # noqa: BLE001
        pass
    try:
        with db.connect() as connection:
            for row in connection.execute(
                    "SELECT title FROM tasks WHERE product_id=? AND title<>''"
                    " ORDER BY created_at DESC LIMIT 5", (str(product_id),)):
                if _looks_like_product(str(row["title"] or "")):
                    return str(row["title"])
    except Exception:  # noqa: BLE001
        pass
    return ""


def _local_profile(product_id, shop_id=""):
    from . import scene_planner
    title = _product_title(product_id, shop_id)
    return scene_planner.profile_from_title(title)


# 生图中心的即梦画布：运营口径固定在「tets」（买家秀用 Image test，见 image_lab.py）。
# 用画布名而不是项目 ID 做默认值：画布重建后只改一条设置就能换回来。
IMAGEGEN_CANVAS = "tets"


def imagegen_project_id(connection) -> str:
    """生图中心固定画布 ID。

    优先级：设置 `imagegen_jimeng_project`（缓存/手填）→ 按 `imagegen_jimeng_canvas`
    指定的名字去画布列表里找（默认 `tets`）→ 都失败才退回 CLI 的「当前画布」。
    这样生图中心不再受「在即梦里点开了哪个画布」影响。
    """
    try:
        cached = str(db.get_setting(connection, "imagegen_jimeng_project", "") or "").strip()
        if cached:
            return cached
        name = str(db.get_setting(connection, "imagegen_jimeng_canvas", IMAGEGEN_CANVAS) or "").strip()
        project = jimeng_image.project_by_name(name) if name else ""
        if project:
            db.set_setting(connection, "imagegen_jimeng_project", project)
            return project
    except Exception:  # noqa: BLE001 - 取画布失败不能影响出图
        pass
    return jimeng_image.project_id()


def gen_settings(connection):
    """即梦生图参数：模型 / 画幅 / 清晰度 / 风格补充词（页面可改，不用动代码）。"""
    model = str(db.get_setting(connection, "buyershow_jimeng_model", "seedream_4.7") or "").strip()
    known = {value for value, _label in JIMENG_MODELS}
    ratio = str(db.get_setting(connection, "buyershow_gen_ratio", ASPECT) or "").strip()
    resolution = str(db.get_setting(connection, "buyershow_gen_resolution", "2K") or "").strip()
    return {
        "model": model if model in known else "seedream_4.7",
        "ratio": ratio if ratio in GEN_RATIOS else ASPECT,
        "resolution": resolution if resolution in GEN_RESOLUTIONS else "2K",
        "style_extra": str(db.get_setting(connection, "buyershow_style_extra", "") or "").strip()[:200],
    }


def _origin_token(connection):
    origin = str(db.get_setting(connection, "buyershow_origin", "") or client.DEFAULT_ORIGIN)
    token = str(db.get_setting(connection, "buyershow_token", "") or "")
    return origin.rstrip("/"), token


def _charge(connection, run_id, product_id, idx, points):
    """差额记账：p.charges[req_id] 换成新值，差值进 run.points。"""
    row = connection.execute(
        "SELECT points, charged FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, product_id, idx)).fetchone()
    if row is None:
        return
    previous = int(row["charged"] or 0)
    delta = int(points) - previous
    connection.execute(
        "UPDATE buyershow_posts SET points=?, charged=?, updated_at=? "
        "WHERE run_id=? AND product_id=? AND idx=?",
        (max(0, int(row["points"] or 0) + delta), int(points), _now(), run_id, product_id, idx))
    connection.execute("UPDATE buyershow_runs SET points=points+?, updated_at=? WHERE run_id=?",
                       (delta, _now(), run_id))


def _as_jpeg(path, quality=92):
    """把即梦下回来的图统一转成真正的 JPEG（不是改后缀）。

    `jimeng_image.download()` 会按服务端 contentType 纠正扩展名——2K 图回的是 png，
    于是同一批里会出现 png/jpg 混着（实测 `...-p1-4.jpg` 和 `...-p1-1.png` 并存）。
    下游（图片空间上传、光合编辑器、共享盘归档）都按 jpg 对账，混格式既难点名也难搜，
    所以在落库前统一转一次。转换失败就保留原文件，绝不因为格式挡住出图。
    """
    path = Path(str(path))
    if path.suffix.lower() in (".jpg", ".jpeg") or not path.is_file():
        return path
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return path
    target = path.with_suffix(".jpg")
    try:
        with Image.open(path) as image:
            image.convert("RGB").save(target, "JPEG", quality=quality,
                                      optimize=True, progressive=True)
    except Exception:  # noqa: BLE001
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass
        return path
    try:
        path.unlink()
    except OSError:
        pass
    return target


def normalize_counts(product_inputs, count, counts=None):
    """把「每个商品各自的套数」理成 {商品ID: 篇数}；没单独给的就不进这个字典。

    counts 可以是 {商品ID: 3} 这样的字典，也可以是 [{product_id, count}] 这种列表；
    值超范围（1~MAX_COUNT）就夹到范围内，读不出来就当没给（退回默认套数）。
    """
    table = {}
    if isinstance(counts, dict):
        pairs = list(counts.items())
    elif isinstance(counts, (list, tuple)):
        pairs = [(str(item.get("product_id") or item.get("product") or ""), item.get("count"))
                 for item in counts if isinstance(item, dict)]
    else:
        pairs = []
    wanted = {str(item.get("product_id")) for item in product_inputs}
    for key, value in pairs:
        product_id = str(key or "").strip()
        if product_id not in wanted:
            continue
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        table[product_id] = max(1, min(MAX_COUNT, number))
    return table


def count_of(run, product_id, counts=None):
    """这一篇所属商品要出几篇：counts 里单独配了就用它，否则用 run["count"] 这个默认套数。"""
    fallback = 4
    try:
        fallback = max(1, min(MAX_COUNT, int(run["count"] or 4)))
    except (KeyError, IndexError, TypeError, ValueError):
        fallback = 4
    table = counts
    if table is None:
        try:
            table = json.loads(run["counts"] or "{}")
        except (KeyError, IndexError, TypeError, ValueError):
            table = {}
    if not isinstance(table, dict):
        return fallback
    try:
        number = int(table.get(str(product_id)) or 0)
    except (TypeError, ValueError):
        return fallback
    return max(1, min(MAX_COUNT, number)) if number else fallback


def create_run(connection, shop_id, product_inputs, count=4, style="model", publish_mode="review",
               prompts=None, mode="free", counts=None, *, defer_references=False,
               max_products=None):
    """product_inputs: [{product_id, image}] —— image 是本地路径或 http(s) URL。

    counts：可选，{商品ID: 篇数} 或 [{product_id, count}] —— 不同商品可以出不同套数；
    没配的商品用 count（默认套数）。
    max_products：单批商品数上限，默认 MAX_PRODUCTS（200）；图文飞轮自动排期传 300。
    """
    if not defer_references:
        ensure_tables(connection)
    if mode not in ("free", "replica"):
        raise ValueError("mode 只能是 free 或 replica")
    count = max(1, min(MAX_COUNT, int(count)))
    if not product_inputs:
        raise ValueError("至少给一个商品")
    limit = int(max_products or MAX_PRODUCTS)
    if len(product_inputs) > limit:
        raise ValueError(f"单批最多 {limit} 个商品")
    counts = normalize_counts(product_inputs, count, counts)
    if mode == "free" and style not in ("product", "model"):
        raise ValueError("style 只能是 product 或 model")
    origin, token = _origin_token(connection)
    if not token:
        raise ValueError("还没有平台 token：先调用 /api/buyershow/token 让执行端读一次")

    provider = provider_of(connection)
    # 即梦走即梦自己的积分，不扣中台点数
    unit = 0 if provider == "jimeng" else int(
        db.get_setting(connection, "buyershow_unit_points", 4) or 4)
    run_id = f"bs-{int(datetime.now().timestamp())}-{uuid4().hex[:8]}"
    now = _now()
    products = [str(item["product_id"]) for item in product_inputs]
    connection.execute(
        "INSERT INTO buyershow_runs (run_id, shop_id, status, mode, style, publish_mode, count,"
        " aspect_ratio, unit_points, prompts, product_ids, points, provider, counts,"
        " created_at, updated_at)"
        " VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
        (run_id, shop_id, mode, style, publish_mode, count, ASPECT, unit,
         json.dumps(prompts or [], ensure_ascii=False), json.dumps(products), provider,
         json.dumps(counts, ensure_ascii=False) if counts else "", now, now))

    uploaded = []
    collecting = []
    for item in product_inputs:
        product_id = str(item["product_id"])
        image = str(item.get("image") or "")
        row_error = ""
        key = ""
        used_image = image
        if defer_references:
            # 日计划与批次须在同一事务提交，参考图交给流水线补采和上传。
            row_error = f"{MISSING_IMAGE_HINT}：等待流水线准备商品参考图"
        else:
            used_image, key, row_error = _prepare_run_reference(
                connection, origin, token, run_id, shop_id, product_id, used_image, collecting)
        uploaded.append({"product_id": product_id, "input_oss_key": key, "error": row_error,
                         "image": str(used_image)[:80]})
        connection.execute(
            "INSERT INTO buyershow_items (run_id, product_id, input_oss_key, image_provided, error, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, product_id, key, bool(image), row_error, now))
        # 这个商品自己的套数（counts 里没配就用默认套数）
        for idx in range(1, counts.get(product_id, count) + 1):
            req_id = f"{run_id}:{product_id}:p{idx}:a1"
            connection.execute(
                "INSERT INTO buyershow_posts (run_id, product_id, idx, req_id, status,"
                " image_keys, topics, created_at, updated_at, error)"
                " VALUES (?, ?, ?, ?, ?, '[]', '[]', ?, ?, ?)",
                (run_id, product_id, idx, req_id, "new" if key else "failed", now, now, row_error))
    total_posts = sum(counts.get(product_id, count) for product_id in products)
    plan_note = (f"{len(products)} 个商品共 {total_posts} 篇"
                 f"（默认 {count} 篇/商品"
                 + ("，其中 " + str(len(counts)) + " 个单独配了套数"
                    if counts else "")
                 + "）")
    db.log(connection, shop_id, "rpa", "买家秀 · 开跑", "排队",
           detail=f"{plan_note}｜{mode}/{style}/{publish_mode}｜{run_id}"
                  + (f"｜{len(collecting)} 个商品缺主图，已自动派采集" if collecting else ""))
    return {"run_id": run_id, "uploaded": uploaded, "collecting": collecting,
            "count": count, "counts": counts, "total_posts": total_posts,
            "unit_points": unit,
            "provider": provider,
            "quote_points": total_posts * unit}


def _prepare_run_reference(connection, origin, token, run_id, shop_id, product_id, used_image, collecting):
    """给一篇准备参考图要用的图片空间 key；失败返回 (图片, 空 key, 原因)。"""
    try:
        if not used_image:
            used_image = resolve_main_image(product_id, shop_id, reject_unusable=True)
        if not used_image:
            # 素材库里没这个商品 → 立刻派一次「采集商品素材」，篇先记失败但会被引擎自动重排
            # （tick 里的 _recover_missing_images 负责闭环），不需要人工再点一次。
            error = client.PlatformError(
                f"{MISSING_IMAGE_HINT}：素材库里没这个商品的图，已自动排队采集，采完会自动重排出图",
                code="NO_IMAGE")
            if _enqueue_collect_once(connection, product_id, shop_id, run_id):
                collecting.append(product_id)
            else:
                error = client.PlatformError(
                    f"{MISSING_IMAGE_HINT}：素材库里没这个商品的图，采集任务已在排队中，等它跑完会自动重排",
                    code="NO_IMAGE")
            raise error
        key = client.upload_image(origin, token, used_image)
    except client.PlatformError as error:
        return used_image, "", str(error)
    return used_image, key, ""


# ------------------------------------------------------------------ 流水线推进
def _plan_scenes(connection, origin, token, run, item_row):
    """规划这一篇的场景。

    关键点（2026-12-03 改）：**场景轴由中台整批排好**，不再让上游按商品各排一次。
    以前走素材大师时它一次只看一个商品，于是 20 个商品撞成 17 个地点 / 5 种光线；
    现在 `scene_planner.batch_axes()` 先用批次种子把地点/动作/光线/机位/人物洗牌、
    (地点,动作) 组合全批去重、并且每款保证「1 个远景 + 1 个近景」。
    - 本地规划器：直接把轴交给 `plan()`；
    - 素材大师：把轴压成一句中文 brief 塞进 `prompts[篇]`（它把 prompts 当场景锚点），
      用户自己填的 prompts 优先，没填的位置才用 brief。
    """
    from . import scene_planner

    product_id = item_row["product_id"]
    prompts = json.loads(run["prompts"] or "[]") or []
    profile = _local_profile(product_id, run.get("shop_id") or "")
    season = scene_planner.season_of(profile.get("title") or "", when=run.get("created_at"))
    # 全批序号：同批商品按 product_id 排序取位置 × 每商品篇数
    siblings = [str(row["product_id"]) for row in connection.execute(
        "SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=? ORDER BY product_id",
        (run["run_id"],))]
    # 每个商品各自的套数（2026-12-18）：counts 里单独配了就用它，没配用默认套数。
    # 批内偏移要按「前面那些商品的实际篇数」累加，不能再用 slot * count 了。
    try:
        counts = json.loads(run["counts"] or "{}")
    except (KeyError, IndexError, TypeError, ValueError):
        counts = {}
    counts = counts if isinstance(counts, dict) else {}
    per_product = [count_of(run, pid, counts) for pid in siblings]
    count = count_of(run, product_id, counts)
    try:
        slot = siblings.index(str(product_id))
    except ValueError:
        slot = 0
    offset = sum(per_product[:slot])
    total_axes = sum(per_product)
    # 机位「同款第 1 篇远景、最后一篇近景」的槽位宽度还是按默认套数算（各商品套数不同，
    # 批次内 (地点, 动作) 唯一这条不受影响，它靠的是全局 index）
    default_count = max(1, min(MAX_COUNT, int(run["count"] or 4)))
    axes = scene_planner.batch_axes(total_axes, count=default_count, style=run["style"],
                                    season=season, seed=f"{run['run_id']}|axes",
                                    outerwear_ok=allows_outerwear(profile.get("title") or ""),
                                    heavy_outer=scene_planner.is_heavy_outerwear(profile=profile),
                                    title=profile.get("title") or "")
    mine = axes[offset:offset + count]
    if text_provider_of(connection) == "local":
        # 中台自建规划器：不调素材大师，画像来自商品标题
        plan = scene_planner.plan(profile, count, style=run["style"], prompts=prompts,
                                  seed=f"{run['run_id']}|{product_id}", offset=offset,
                                  axes=mine)
        plan["unit_points"] = 0
    else:
        # 素材大师：用本地 brief 当 prompts（用户填的优先），把多样性交给中台兜
        values = []
        for index in range(count):
            if index < len(prompts) and str(prompts[index] or "").strip():
                values.append(prompts[index])
            else:
                values.append(scene_planner.brief(mine[index % len(mine)], profile,
                                                  style=run["style"]) if mine else None)
        # 先提交事务再发 HTTP：scene-plan 实测 21~25 秒，握着 SQLite 写锁等它返回，
        # 会让其他模块（视频发布、总览接口）全部排队甚至 500（2026-12-09 实测）。
        connection.commit()
        plan = client.scene_plan(origin, token, item_row["input_oss_key"], product_id,
                                 count, prompts=values, style=run["style"],
                                 run_id=run["run_id"])
        plan.setdefault("product", {})["season"] = season
    connection.execute(
        "UPDATE buyershow_items SET scenes=?, product_meta=?, updated_at=? "
        "WHERE run_id=? AND product_id=?",
        (json.dumps(plan["scenes"], ensure_ascii=False),
         json.dumps(plan.get("product") or {}, ensure_ascii=False), _now(),
         run["run_id"], product_id))
    if plan.get("unit_points") and str(run.get("provider") or "") != "jimeng":
        connection.execute("UPDATE buyershow_runs SET unit_points=? WHERE run_id=?",
                           (int(plan["unit_points"]), run["run_id"]))
    return plan


def _discard_copy_job(key):
    future, _deadline = _COPY_JOBS.pop(key)
    if not future.cancel() and not future.done():
        _COPY_EXPIRED.add(future)


def copy_wait_seconds(connection) -> int:
    """素材大师文案的等待预算（秒）。到点没回就用本地稿补缺，调度线程不等外部 I/O。"""
    try:
        value = int(db.get_setting(connection, "buyershow_copy_wait", COPY_WAIT_DEFAULT))
    except (TypeError, ValueError):
        value = COPY_WAIT_DEFAULT
    return max(COPY_WAIT_RANGE[0], min(COPY_WAIT_RANGE[1], value))


def _poll_copy_request(origin, token, run_id, product_id, input_key, budget=None):
    """返回 (候选列表, 兜底原因)：候选 None = 还在预算内等待，调度器先推进别的商品。

    原因取值：""（拿到上游稿）/ timeout / error / empty / busy —— 记进 copy_meta 供追溯。
    """
    key = (run_id, product_id, input_key)
    budget = int(budget or client.COPY_TIMEOUT)
    now = time.monotonic()
    if key not in _COPY_JOBS:
        active = sum(not future.done() for future, _deadline in _COPY_JOBS.values())
        if active + len(_COPY_EXPIRED) >= COPY_WORKERS:
            # 仍有正常请求时等下一轮。若线程都被超时连接占住，直接走本地文案。
            return ([], "busy") if len(_COPY_EXPIRED) >= COPY_WORKERS else (None, "")
        future = _COPY_POOL.submit(client.copy, origin, token, input_key, timeout=budget)
        _COPY_JOBS[key] = (future, now + budget)

    future, deadline = _COPY_JOBS[key]
    if future.done():
        del _COPY_JOBS[key]
        try:
            result = list(future.result() or [])
        except Exception as error:
            LOGGER.warning("素材大师文案调用失败，改用本地文案（%s）", type(error).__name__)
            return [], "error"
        return (result, "") if result else ([], "empty")
    if now < deadline:
        return None, ""
    _discard_copy_job(key)
    LOGGER.warning("素材大师文案超过 %s 秒，改用本地文案", budget)
    return [], "timeout"


# ------------------------------------------------------------ 文案去重与渠道规则
TAG_RE = re.compile(r"#[^#\s，。,.!！?？；;]{1,16}")


def strip_topics(text: str) -> str:
    """去掉正文里的 #话题（搜推图文要求标题和正文都不带话题）。"""
    body = TAG_RE.sub(" ", str(text or ""))
    return re.sub(r"\s{2,}", " ", body).strip()


def soutui_copy(title: str, body: str) -> tuple[str, str]:
    """搜推图文：标题和正文都不带话题（话题只走光合）。"""
    return strip_topics(str(title or ""))[:COPY_TITLE_LIMIT], strip_topics(str(body or ""))[:1000]


def guanghe_caption(body: str, topics=()) -> str:
    """光合图文：正文后面补话题，正文里已经有的不再追加，话题本身去重。"""
    text = str(body or "").strip()
    present = {tag.casefold() for tag in TAG_RE.findall(text)}
    extra = []
    for raw in topics or []:
        tag = str(raw or "").strip()
        if not tag:
            continue
        if not tag.startswith("#"):
            tag = f"#{tag}"
        if tag.casefold() in present or tag in extra:
            continue
        extra.append(tag)
    return (text + (" " + " ".join(extra) if extra else "")).strip()[:1000]


def _copy_key(text: str) -> str:
    """标准化后用于判重：去掉话题、空白和标点，大小写折叠。"""
    return re.sub(r"[\W_]+", "", strip_topics(text)).casefold()


def recent_copy_keys(connection, shop_id, product_id, *, days=COPY_DEDUPE_DAYS,
                     exclude_run_id=""):
    """同店同商品近 N 天已经用过的标题/正文（含其他批次），用于判重。

    只排除本次正在排的批次（exclude_run_id），跨批次重复一律算重复。
    """
    keys = {"titles": set(), "bodies": set()}
    try:
        rows = connection.execute(
            "SELECT p.run_id, p.title, p.body FROM buyershow_posts p"
            " JOIN buyershow_runs r ON r.run_id=p.run_id"
            " WHERE r.shop_id=? AND p.product_id=? AND r.created_at>=datetime('now', ?)"
            " AND p.run_id<>?",
            (str(shop_id or ""), str(product_id), f"-{int(days)} days", str(exclude_run_id or ""))).fetchall()
    except sqlite3.OperationalError:
        return keys
    for row in rows:
        title_key, body_key = _copy_key(row["title"] or ""), _copy_key(row["body"] or "")
        if title_key:
            keys["titles"].add(title_key)
        if body_key:
            keys["bodies"].add(body_key)
    return keys


def recent_batch_lines(connection, shop_id, *, days=COPY_DEDUPE_DAYS, cap=800):
    """同店近 N 天已经写出去过的**句子**（跨商品，2026-12-24）。

    撞句体检：本地文案 40 个商品 × 6 篇里，28% 的句子被多个商品共用（一句最多 10 个商品用）。
    整篇指纹判重（recent_copy_keys）只管同商品，句子级完全没管。
    这里把最近的句子攒成一个集合交给 copy_writer.write(avoid_lines=...)，让同期的商品别撞同一句。
    """
    try:
        rows = connection.execute(
            "SELECT p.body FROM buyershow_posts p JOIN buyershow_runs r ON r.run_id=p.run_id"
            " WHERE r.shop_id=? AND r.created_at>=datetime('now', ?)"
            " AND COALESCE(p.body,'')<>'' ORDER BY p.created_at DESC LIMIT ?",
            (str(shop_id or ""), f"-{int(days)} days", int(cap))).fetchall()
    except sqlite3.OperationalError:
        return set()
    lines = set()
    for row in rows:
        for line in str(row["body"] or "").splitlines():
            line = line.strip()
            if line:
                lines.add(line)
    return lines


def _plan_copy(connection, origin, token, run, item_row):
    """返回 None 表示仍在等待上游，请调度器继续推进其他商品。

    任务书 §4 的取舍：场景永远走本地；素材大师文案异步等（预算 `buyershow_copy_wait`，默认 45 秒），
    到点没回、报错或候选不足，只用**本地稿补齐缺的那几套**；本地稿同样过文案校验和去重；
    已落库的候选不再被改写（tick 里 copies 非空就不会再进来）。
    """
    from . import copy_guard, copy_writer

    run_id, product_id = run["run_id"], item_row["product_id"]
    shop_id = str(run.get("shop_id") or "")
    count = count_of(run, product_id)
    started = time.monotonic()
    budget = copy_wait_seconds(connection)
    upstream = []
    fallback = ""
    if copy_provider_of(connection) == "beicai":
        upstream, fallback = _poll_copy_request(origin, token, run_id, product_id,
                                                item_row["input_oss_key"], budget=budget)
        if upstream is None:
            return None
    else:
        fallback = "local_provider"

    profile = _local_profile(product_id, shop_id)
    product_title = str(profile.get("title") or "")
    points = copy_writer.selling_points(product_title)
    used_recent = recent_copy_keys(connection, shop_id, product_id, exclude_run_id=run_id)
    variants, titles, bodies, angles = [], set(), set(), []
    dropped = {"duplicate": 0, "guard": 0}

    def add_unique(candidates, source):
        for candidate in candidates:
            if len(variants) >= count:
                break
            title = str(candidate.get("title") or "").strip()[:COPY_TITLE_LIMIT]
            body = str(candidate.get("body") or "").strip()[:1000]
            title_key, body_key = _copy_key(title), _copy_key(body)
            if not title_key or not body_key:
                continue
            if title_key in titles or body_key in bodies:
                dropped["duplicate"] += 1
                continue
            if title_key in used_recent["titles"] or body_key in used_recent["bodies"]:
                dropped["duplicate"] += 1
                continue
            issues = copy_guard.problems(product_title, title, body, candidate.get("topics") or [])
            if issues:
                dropped["guard"] += 1
                continue
            angle = str(candidate.get("angle") or "").strip()
            if not angle and points:
                # 同商品的多篇按卖点轮转：第 1 篇讲第 1 个卖点，第 2 篇换下一个
                angle = points[len(variants) % len(points)]
            variants.append(dict(candidate, title=title, body=body, source=source, angle=angle))
            titles.add(title_key)
            bodies.add(body_key)
            if angle and angle not in angles:
                angles.append(angle)

    add_unique(upstream, "beicai")
    filled = "beicai" if len(variants) >= count else "mixed" if variants else "local"
    if len(variants) < count:
        try:
            scenes = json.loads(item_row["scenes"] or "[]")
        except (TypeError, ValueError):
            scenes = []
        # 2026-12-24：本地稿也要避开「本批次其它商品」和「同店近 30 天」已经写过的句子
        # （撞句体检：40 个商品 × 6 篇里 28% 的句子被多个商品共用）
        avoid_lines = recent_batch_lines(connection, shop_id)
        avoid_titles = set()
        try:
            for row in connection.execute(
                    "SELECT body FROM buyershow_posts WHERE run_id=? AND COALESCE(body,'')<>''",
                    (run_id,)):
                avoid_lines.update(line.strip() for line in str(row["body"] or "").splitlines()
                                   if line.strip())
            for row in connection.execute(
                    "SELECT p.title FROM buyershow_posts p JOIN buyershow_runs r USING(run_id)"
                    " WHERE r.shop_id=? AND p.product_id=? AND p.run_id<>?"
                    " AND r.created_at>=datetime('now', ?) AND COALESCE(p.title,'')<>''",
                    (shop_id, str(product_id), run_id, f"-{int(COPY_DEDUPE_DAYS)} days")):
                avoid_titles.add(str(row["title"] or ""))
        except sqlite3.OperationalError:
            pass
        add_unique(copy_writer.write(profile, scenes, count * 4, seed=f"{run_id}|{product_id}",
                                     avoid_lines=avoid_lines, avoid_titles=avoid_titles),
                   "local")
        if not fallback and len(variants) < count:
            fallback = "candidates_short"

    meta = {"source": filled, "required": count, "candidates": len(upstream),
            "fallback": fallback, "elapsed_ms": int((time.monotonic() - started) * 1000),
            "budget_s": budget, "angles": angles, "points": points[:3], "dropped": dropped,
            "duplicate_keys": len(used_recent["titles"]) + len(used_recent["bodies"])}
    connection.execute(
        "UPDATE buyershow_items SET copies=?, copy_meta=?, updated_at=? WHERE run_id=? AND product_id=?",
        (json.dumps(variants, ensure_ascii=False), json.dumps(meta, ensure_ascii=False), _now(),
         run_id, product_id))
    return variants


def make_video(connection, run_id, product_id, idx, picks=None, prompt="",
               duration=8, ratio="", resolution="", model="", timeout=900):
    """把这一篇勾选的图转成一条视频（后台线程跑，接口秒回）。

    picks：选哪几张（0 起下标），不给就是整篇 4 张；只发前 9 张（模型上限）。
    """
    import threading

    from . import video_gen

    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if run is None or post is None:
        raise ValueError("批次或篇不存在")
    if post["publish"] == "soutui_only":
        raise ValueError("合并篇仅用于搜推图文")
    try:
        keys = json.loads(post["image_keys"] or "[]")
    except (TypeError, ValueError):
        raise ValueError("图片 keys 不是合法 JSON") from None
    root = Path(flow.ROOT)
    paths = []
    for key in keys:
        text = str(key or "")
        if text.startswith("local:"):
            candidate = (root / text.split(":", 1)[1]).resolve()
            if candidate.is_file():
                paths.append(candidate)
    if not paths:
        raise ValueError("本地没有图，先出图再生成视频")
    chosen = list(range(len(paths)))
    if picks:
        wanted = []
        for value in picks:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if 0 <= number < len(paths) and number not in wanted:
                wanted.append(number)
        if wanted:
            chosen = sorted(wanted)[:video_gen.MAX_REFS]
    picked_paths = [paths[index] for index in chosen]
    gen = gen_settings(connection)
    options = {
        "prompt": str(prompt or "").strip()[:1500],
        "duration": int(duration or 8),
        "ratio": str(ratio or gen["ratio"] or video_gen.DEFAULT_RATIO),
        "resolution": str(resolution or ("720p")),
        "model": str(model or video_gen.DEFAULT_MODEL),
        "timeout": int(timeout or 900),
    }
    connection.execute(
        "UPDATE buyershow_posts SET video_status='generating', video_prompt=?, updated_at=?"
        " WHERE run_id=? AND product_id=? AND idx=?",
        (options["prompt"], _now(), run_id, str(product_id), int(idx)))
    connection.commit()
    db.log(connection, str(run["shop_id"] or ""), "rpa", "买家秀 · 生视频", "排队",
           detail=f"{product_id} 第 {idx} 篇｜{len(picked_paths)} 张参考图｜"
                  f"{options['model']} {options['ratio']} {options['resolution']} {options['duration']}s")

    def worker():
        from . import db as database
        try:
            with database.connect() as own:
                _run_video_post(own, run_id, product_id, int(idx), picked_paths, options)
        except Exception as error:  # noqa: BLE001
            with database.connect() as own:
                own.execute(
                    "UPDATE buyershow_posts SET video_status='failed', error=?, updated_at=?"
                    " WHERE run_id=? AND product_id=? AND idx=?",
                    (f"生视频失败：{str(error)[:180]}", _now(), run_id, str(product_id), int(idx)))

    threading.Thread(target=worker, name=f"video-{product_id}-{idx}", daemon=True).start()
    return {"run_id": run_id, "product_id": str(product_id), "idx": int(idx),
            "images": len(picked_paths), "options": options}


def video_provider_of(connection):
    """视频通道：jimeng（即梦 CLI，已实测）/ gemini（Veo API，需 key）/ gemini_web（网页 RPA）。"""
    value = str(db.get_setting(connection, "buyershow_video_provider", "jimeng") or "jimeng")
    value = value.strip().lower()
    if value in ("gemini", "gemini_web"):
        return value
    return "jimeng"


def _run_video_post(connection, run_id, product_id, idx, picked_paths, options):
    """真正干活：按通道生成 → 下载 → 归档 → 回写 video_key。"""
    from . import archive as archive_module
    from . import video_gen

    provider = video_provider_of(connection)
    if provider == "gemini_web":
        # 网页 RPA：交给执行端在集团店浏览器里跑（和服务端线程互斥，一条一条来）
        from . import engine as engine_module
        run_row = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                     (run_id,)).fetchone()
        shop_id = str(dict(run_row)["shop_id"]) if run_row is not None else ""
        download_dir = Path(db.DATA) / "tmp" / "gemini-downloads"
        download_dir.mkdir(parents=True, exist_ok=True)
        rpa_id = engine_module.enqueue_gemini_video(
            connection, shop_id, run_id, str(product_id), int(idx),
            str(picked_paths[0]), options["prompt"], timeout_min=8,
            download_dir=str(download_dir))
        engine_module.wake()
        return {"queued": rpa_id, "provider": provider}
    if provider == "gemini":
        api_key = str(db.get_setting(connection, "gemini_api_key", "") or "")
        model = str(db.get_setting(connection, "gemini_video_model",
                                  "veo-3.0-generate-001") or "veo-3.0-generate-001")
        result = video_gen.generate_gemini(
            options["prompt"], picked_paths, model=model, aspect=options["ratio"],
            duration=max(4, min(8, int(options["duration"]) or 8)), api_key=api_key,
            timeout=options["timeout"])
        folder = video_gen.make_video_dir(run_id)
        saved = video_gen.download_gemini(result["video_uri"], folder / f"{product_id}-p{idx}.mp4",
                                          api_key=api_key)
        credits = 0
    else:
        project = imagegen_project_id(connection)
        resources = []
        for order, path in enumerate(picked_paths, 1):
            resources.append(jimeng_image.upload_reference(
                str(path), project=project, name=f"{product_id}-p{idx}-v{order}"))
        # 先报价：视频按条扣即梦积分（实测 5s/720p = 100），超过上限就不跑
        quote = {}
        ceiling = int(db.get_setting(connection, "buyershow_video_credit_ceiling", 300) or 300)
        try:
            quote = video_gen.quote(options["prompt"], resources, model=options["model"],
                                    ratio=options["ratio"], resolution=options["resolution"],
                                    duration=options["duration"], project=project)
        except Exception as error:  # noqa: BLE001
            quote = {"ok": False, "error": str(error)[:120]}
        credits = int((quote or {}).get("max_credits") or 0)
        if credits and ceiling and credits > ceiling:
            raise RuntimeError(
                f"报价 {credits} 积分超过上限 {ceiling}（可在设置 buyershow_video_credit_ceiling 调整）")
        result = video_gen.generate(
            options["prompt"], resources, model=options["model"], ratio=options["ratio"],
            resolution=options["resolution"], duration=options["duration"],
            project=project, timeout=options["timeout"])
        folder = video_gen.make_video_dir(run_id)
        saved = video_gen.download_video(result["resource_ids"][0],
                                         folder / f"{product_id}-p{idx}.mp4", project=project)
    relative = saved["path"].relative_to(jimeng_image.ROOT).as_posix()
    key = f"local:{relative}"
    archive_dir = ""
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                             (run_id,)).fetchone()
    shop_id = str(dict(run)["shop_id"]) if run is not None else ""
    try:
        info = archive_module.archive_images(
            connection, shop_id=shop_id, product_id=str(product_id),
            paths=[saved["path"]], run_id=run_id)
        archive_dir = str(info.get("dir") or "")
    except Exception:  # noqa: BLE001
        archive_dir = ""
    connection.execute(
        "UPDATE buyershow_posts SET video_key=?, video_status='ready', video_archive_dir=?,"
        " error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
        (key, archive_dir, _now(), run_id, str(product_id), int(idx)))
    db.log(connection, shop_id, "rpa", "买家秀 · 生视频", "完成",
           detail=f"{product_id} 第 {idx} 篇｜{saved['path'].name}｜"
                  f"{saved['path'].stat().st_size // 1024}KB｜消耗 {credits or '-'} 积分"
                  + (f"｜归档 {archive_dir}" if archive_dir else ""))
    # 同步进视频仓库（坑位发布在那里做）
    try:
        from . import videos as videos_module
        videos_module.register(connection, path=key, run_id=run_id, product_id=str(product_id),
                               idx=int(idx), archive_dir=archive_dir, source=provider,
                               prompt=options["prompt"], note="买家秀生视频",
                               poster=str(keys[0]) if keys else "")
    except Exception:  # noqa: BLE001
        pass
    return key
    return key


def _submit_jimeng(connection, run, item_row, post):
    """即梦模式：标记 generating + 起线程（生成 40s 级别，不能卡住调度线程）。"""
    import threading
    run_id, product_id, idx = run["run_id"], item_row["product_id"], int(post["idx"])
    # 首次准备参考图时锁定 A / B / 同色备选（锁过就不再选；采不到素材时返回 None，走老逻辑）
    try:
        lock_reference(connection, run_id, product_id, str(run.get("shop_id") or ""))
    except Exception:  # noqa: BLE001 - 锁参考图失败不能挡出图
        LOGGER.warning("锁参考图失败，按原逻辑选图", exc_info=True)
    # 用户指定的图片走上传后的直链，自动选图从同批已采集的素材选择。
    ref_source = ""
    if not item_row.get("image_provided"):
        ref_source = resolve_main_image(product_id, str(run.get("shop_id") or ""), reject_unusable=True)
    if not ref_source:
        fallback_origin, _fallback_token = _origin_token(connection)
        ref_source = client.image_url(fallback_origin, item_row["input_oss_key"])
    copies = json.loads(item_row["copies"] or "[]")
    copy_item = copies[(idx - 1) % len(copies)] if copies else {}
    if post.get("regen_plan"):
        copy_item = {"title": post["title"], "body": post["body"],
                     "topics": json.loads(post["topics"] or "[]")}
    connection.execute(
        "UPDATE buyershow_posts SET status='generating', submitted_at=?, updated_at=?, next_at=?,"
        " title=?, body=?, topics=? WHERE run_id=? AND product_id=? AND idx=?",
        (_now(), _now(), _now(),
         str(copy_item.get("title") or "")[:60], str(copy_item.get("body") or "")[:1000],
         json.dumps(copy_item.get("topics") or [], ensure_ascii=False),
         run_id, product_id, idx))
    connection.commit()

    def worker():
        from . import db as database
        try:
            with database.connect() as own:
                _run_jimeng_post(own, run_id, product_id, idx, ref_source)
        except Exception as error:  # noqa: BLE001
            with database.connect() as own:
                own.execute(
                    "UPDATE buyershow_posts SET status='failed', error=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=? AND status='generating' AND regen_plan=?",
                    (f"即梦生成失败：{str(error)[:180]}", _now(), run_id, product_id, idx,
                     post.get("regen_plan") or ""))

    threading.Thread(target=worker, name=f"jimeng-{idx}", daemon=True).start()
    return {"task_id": f"jimeng-{run_id[-6:]}-p{idx}", "unit_points": 0, "provider": "jimeng"}



# 即梦 CLI 是「单画布会话」：多个篇同时跑会互相踩状态，报
# `The request conflicts with the current state`（下载/提交阶段的状态机冲突）。
# 所以对即梦的调用做进程内串行 + 撞上冲突退避重试一次。
_JIMENG_LOCK = None


def _jimeng_call(action, attempts=3, base=6.0):
    """串行执行即梦调用；遇到「状态冲突」类错误退避重试。"""
    global _JIMENG_LOCK
    import threading
    import time as _time

    if _JIMENG_LOCK is None:
        _JIMENG_LOCK = threading.Lock()
    last = None
    for attempt in range(1, attempts + 1):
        try:
            with _JIMENG_LOCK:
                return action()
        except Exception as error:  # noqa: BLE001 - 只有状态冲突才重试，其它原样抛出
            last = error
            message = str(error).lower()
            if "conflict" not in message or attempt == attempts:
                raise
            _time.sleep(base * attempt)
    if last is not None:
        raise last


# 人物款质感词（Look: …）。2026-12-15 加回：12-09 起人物款没有质感词。
# 只在 12-09 线上 prompt 第一句后插一行 Look，其余文字不动（单变量）。
# 6 条取自 12-15 审查后的版本（删掉与机位/色温冲突的 3 条）。改这里必须重跑 tools/verify_prompt.py。
MODEL_LOOKS = (
    "手机随手拍，轻微噪点，不是棚拍",
    "胶片质感，颗粒感明显，轻微漏光",
    "生活抓拍，抓拍感强，允许轻微手抖",
    "旧手机拍的，暗部有噪点，宽容度低",
    "对焦略浅，前景轻微失焦",
    # 2026-12-19：原来是「干净的数码直出，色彩克制，不加滤镜」——出来脸发硬、像锐化过；
    # 换成带一点手机原图感、肤色偏暖的说法，这一档不再引导模型做「锐而干净」的皮肤。
    "手机原图直出，肤色偏暖，画面不做修饰",
    # 2026-12-23 扩容（运营）：原来只有 6 条，最新批次 112 篇里每条被用 15~22 次。
    # 补韩系手机 6 条 + 其它画风 6 条 → 18 条。设备名只当手感参考，画风照样按韩系简约写。
    "iPhone XR 前置自拍，肤色冷白，轻微噪点，韩系清透滤镜",
    "iPhone XS Max 原相机直出，暖调柔光，轻微过曝，韩系日常感",
    "iPhone 11 人像模式 2 倍拍，背景奶油虚化，冷白肤色，韩系杂志风",
    "iPhone 11 前置室内灯下，肤色偏粉，细节真实不磨皮，韩系学生风",
    "iPhone XR 后置广角，边缘轻微畸变，阳光高光微溢，韩系街拍",
    "iPhone XS Max 人像光效，侧脸轮廓光，颗粒细，韩系胶片感",
    "微单 35mm，柔焦，肤色自然，日系通透",
    "卡片机闪光灯直闪，硬光，夜街颗粒",
    "胶卷 400 度，暖黄偏绿，颗粒粗",
    "长焦 85mm，背景压缩，自然人像",
    "手机 0.5 倍超广角，画面轻微变形，街头随手拍",
    "阴天手机直出，低对比，冷淡调",
)


# 2026-12-29：Look 和场景光线/机位是两条独立的池子（Look 用 run|product 的 hash 选，光/机位由排期轴定），
# 12-23 把 MODEL_LOOKS 从 6 条扩到 18 条时没有再过一遍「光/机位冲突」（12-15 只审过老的 6 条）→
# 出现「场景：阴天漫射光 / Look：卡片机闪光灯直闪，硬光，夜街颗粒」这种自相矛盾。
# 这里给带强场景假设的几条 Look 做兼容检查；选 Look 时从 hash 起点往后顺延到第一条兼容的。
_LOOK_BACK_CAMERAS = ("over-the-shoulder angle", "three-quarter view from behind")


def _light_scene_tags(light_en):
    """英文光线 → (scene_planner.light_sky 天色标签, 是否室内光)。认不出的光线用英文关键字兜底。"""
    from . import scene_planner as sp

    key = str(light_en or "").strip().lower()
    if not key:
        return set(), False, False
    pairs = list(sp.LIGHTS) + [pair for rows in sp.SEASON_LIGHTS.values() for pair in rows]
    for zh, en in pairs:
        if str(en).strip().lower() == key:
            return sp.light_sky(zh), zh in sp.INDOOR_LIGHTS, True
    tags = set()
    if any(w in key for w in ("overcast", "grey", "rain", "snow")):
        tags.add("overcast")
    if any(w in key for w in ("sunlight", "sun", "daylight", "midday", "morning light", "dappled", "golden")):
        tags.add("sun")
    if any(w in key for w in ("dusk", "twilight", "neon", "night", "evening")):
        tags.add("dusk")
    indoor = any(w in key for w in ("indoor", "tungsten", "fluorescent", "lamp", "mirror light",
                                     "under-cabinet", "air-conditioner", "screen", "corridor",
                                     "window", "curtain"))
    return tags, indoor, bool(tags or indoor)


def look_fits_scene(look, light_en="", camera_en=""):
    """这条 Look 的强场景假设和当篇的光线/机位是否互相打架（没信息时不拦）。"""
    text = str(look or "")
    camera = str(camera_en or "").strip().lower()
    tags, indoor, known = _light_scene_tags(light_en)
    if known:
        if "卡片机闪光灯直闪" in text and "dusk" not in tags:
            return False                       # 夜街硬光 ≠ 白天/阴天/室内白天
        if "阳光高光微溢" in text and "sun" not in tags:
            return False                       # 说要阳光 ≠ 阴天/雨天/室内/黄昏后
        if "阴天手机直出" in text and "overcast" not in tags:
            return False                       # 说阴天 ≠ 晴天/室内灯/夜景
        if "前置室内灯下" in text and not indoor:
            return False                       # 室内灯下 ≠ 户外光
    if camera:
        if ("前置自拍" in text or "前置室内灯下" in text) and camera in _LOOK_BACK_CAMERAS:
            return False                       # 前置自拍不可能同时是过肩/侧后方（背对镜头）
        if "0.5 倍超广角" in text and camera == "long-lens shot with compressed background":
            return False                       # 0.5× 超广角 ≠ 长焦压缩
    return True


# 商品锁定段（2026-12-15 从生图实验台搬到产线）：参考图换成白底平铺后，模型对「这件衣服长什么样」
# 更依赖文字，所以把商品特征显式写进去，并要求颜色/图案位置/版型/细节和参考图逐项一致。
# 特征来源：buyershow_items.product_meta.features（本地规划器 = 按标题解析；素材大师 = 看图写的）。
PRODUCT_LOCK_ZH = (
    "商品锁定：衣服必须就是参考图里这一件{features_zh}。颜色、图案及其位置、版型、"
    "领口/门襟/纽扣/袖口/下摆等细节都和参考图一致；不要改款、不要改色、不要换图案、"
    "不要挪动细节位置，不要自己加 logo 或花纹；不要改材质（毛绒不要画成毛呢、针织不要画成梭织）、"
    "不要加减任何部件（无袖不能加袖子，有袖不能变无袖；参考图没有帽子就不要加帽子或帽兜），"
    # 2026-12-21：1098579695122 后背凭空多了一块深灰罗纹拼块 —— 参考图只有正面，
    # 场景又是过肩（背面）视角，模型必须「补全」背面，而 features 里写着「撞色」没写位置，
    # 它就把领口那圈深灰放大成了肩背轭部。所以写明：参考图没拍到的部位按同色延续，不许自己安排拼色。
    "参考图没拍到的部位（背面、侧面、里侧）一律按同一颜色、同一面料延续，"
    "不要自己加拼色块、横向拼接、轭部、条纹或口袋，也不要自己补图案、提花、印花、刺绣或 logo"
    "（参考图没拍到的背面不要凭空加图案）；撞色只出现在参考图已有的部位和位置，位置不许换；"
    "商品结构一处都不能动。"
)
PRODUCT_LOCK_EN = (
    "The garment must be exactly the reference item{features_en}: keep the colour, the pattern "
    "and its placement, the silhouette, trims, seams and buttons identical; do not redesign or recolour it, "
    "do not change the fabric, and do not add or remove any part (a sleeveless piece stays sleeveless; "
    "no hood or hat unless the reference has one). Unseen surfaces (back, sides, inside) continue in the "
    "same colour and fabric — no invented colour-block panels, yokes, stripes, patterns, jacquard, "
    "prints or embroidery; colour blocking stays exactly where the reference has it."
)
# 2026-12-22：「参考图有的就一颗不少地保留，参考图没有的才不许加」——条件式的一句，
# 对所有上衣都加上。这样标题没写「扣」也不会把「有扣子要保持原样」那条约束抹掉。
# 2026-12-22 二次（运营）：否定半句把「口袋、拉链、刺绣」也点名——牛仔裤那篇第 1 张
# 大腿被加了两只工装口袋，原句只说「参考图上没有的不要自己加（套头款不加门襟、纽扣、拉链）」，
# 括号里没提口袋。
# 字数压到最短：这条要跟「参考图一致」的原有约束共存，整条 prompt 还不能超上限
# （jimeng_image.PROMPT_LIMIT，2026-12-22 起 3000）。
NO_EXTRA_PARTS_ZH = ("参考图上有的门襟、纽扣、拉链、口袋、刺绣、字母照原样一颗不少地保留；"
                     "参考图上没有的门襟、纽扣、拉链、口袋、刺绣也不要自己加"
                     "（套头款不加门襟、纽扣、拉链）。")
NO_EXTRA_PARTS_EN = ("Keep every placket, button, zip, pocket or embroidery the reference has; "
                     "add none it lacks — no extra pocket, zip, embroidery, placket or button "
                     "(and no placket, buttons or zip on a pullover). ")
# 2026-12-30 运营：1101977357648-p8-4 参考图是无扣圆领套头毛衣，提示词也已写
# 「不要加门襟/纽扣/拉链」，同一请求的 4 张里仍只有最后一张被改成带 7 颗扣子的开衫。
# 对标题能确定是套头款的衣服，再加一段「正面是一整片连续面料、不是左右两片开衫」的
# 明确结构约束；只按标题判定，有开衫/外套/衬衫/扣等门襟词的商品不受影响。
PULLOVER_FRONT_ZH = ("这件商品是套头款，不是开衫：前身从领口到下摆是一整片连续的面料，"
                     "胸前正中没有竖向开口，不要生成开衫，胸前不要出现门襟、纽扣、扣眼或拉链。")
PULLOVER_FRONT_EN = ("This garment is a pullover, not a cardigan: the front is one continuous "
                     "piece of fabric from neckline to hem with no centre-front opening; "
                     "never add a placket, buttons, buttonholes or zipper. ")
# 2026-12-30 运营 1074431724205：参考图是闭合的单头拉链 + 顶部一个长拉片；
# 模型给夹克加了底部第二个拉链头并把拉链拉开成斜线。只保留“照参考图”的通用约束不够，
# 对有拉链的商品明确锁定：闭合状态、单个拉链头、拉链齿成直线，长拉片照原样。
ZIP_LOCK_ZH = ("拉链必须对照参考图：参考图拉合就保持完全拉合，拉链齿是一条连续笔直的线；"
               "拉链头的数量、位置和长拉片照参考图，不要额外加第二个拉链头，"
               "不要把拉链拉开一半或画成斜线。")
ZIP_LOCK_EN = ("The zipper must match the reference: keep it fully zipped when the reference is zipped, "
               "as one continuous straight line; keep the same number and position of pulls and the same "
               "long pull tab — never add a second slider or open it halfway. ")
# 2026-12-22 运营：「1104034788322 重出的图背面还是全都有图案」。
# 该商品 10 张主图全是正面（胸口、袖口、下摆各几只小羊），背面一张都没有；
# 光靠商品锁定段里那句「参考图没拍到的背面不要凭空加图案」没管住，模型照样把正面的
# 小羊铺满后背（机位是过肩视角、地点是衣柜前的镜子，画面主体就是后背）。
# 所以图案款的提示词再加一句**短的、说清结果的**：背面是素面、不要复制正面的图案；
# 放在尾部否定清单旁边（模型对尾部的中文否定句跟随更稳）。
# 2026-12-30 运营：背对镜头没问题（用于丰富姿势），要守的是「正面印花不能画到后背」。
# 因此不限制背身机位，只把「背面素面、正面图案只留在正面」写得更明确。
ONLY_FRONT_PLAIN_ZH = ("人物可以正面、侧面或背对镜头；参考图没拍到背面时，背面必须是同色同面料的素面，"
                        "只有正面才有的刺绣、提花、印花、卡通、字母图案一律不得出现在后背。")
ONLY_FRONT_PLAIN_EN = ("The model may face away, but if she turns around the back must be plain in the same "
                       "colour and fabric — never copy front-only embroidery, jacquard, prints, cartoons or lettering to the back. ")
# 2026-12-23：蹲下/坐下这类动作会让下半身入镜；没写清楚，模型就画光腿
#（1089832261643 中长款毛呢大衣蹲下系鞋带 → 出来是光腿）
LEGS_COVERED_ZH = "下身穿长裤，不要露腿、不要露大腿。"
LEGS_COVERED_EN = "Long trousers on the lower body; never bare legs. "


# 穿搭约束（2026-12-17）：冬季户外场景模型会自己给人物加大衣、围巾、贝雷帽，
# 盖住商品、颜色还和商品撞（蓝毛衣外面套炭灰大衣+灰围巾）。商品不是外套时它必须是最外层。
OUTERWEAR_RE = re.compile(r"外套|夹克|大衣|羽绒|棉服|棉衣|棉袄|派克|风衣|皮衣|西装|马甲|马夹|背心|坎肩|斗篷|披肩|开衫")
WARDROBE_TOP_ZH = ("穿搭：这件就是最外层，不要再套外套、大衣、披肩，不戴围巾和帽子，商品不能被任何东西遮挡；"
                   "其他衣物和配饰只用黑、白、米、灰、驼这类低饱和中性色，不要出现和商品抢色或撞色的颜色。")
WARDROBE_TOP_EN = "Outermost layer: no coat, jacket, scarf or hat over it; other items in muted neutrals."
WARDROBE_OUTER_ZH = ("穿搭：里面只搭一件简单的中性色内搭，不要再叠穿另一件外套，不戴大围巾挡住商品；"
                     "其他衣物和配饰只用黑、白、米、灰、驼这类低饱和中性色，不要和商品撞色。")
WARDROBE_OUTER_EN = "Plain neutral inner layer only, no second coat, no bulky scarf; other items in muted neutrals."
# 2026-12-18：冬季马甲（羽绒/棉/羊羔绒/加厚…）本身没袖子，模型会顺手给人物穿短袖或无袖内搭，
# 露出上臂 → 马甲版型和叠穿关系都不可信。这条要求袖长必须盖住可见手臂，马甲在最外层。
WARDROBE_VEST_ZH = ("穿搭：马甲穿在最外层，里面搭一件无图案的中性色长袖内搭，袖子要盖住所有可见手臂，"
                    "不能露上臂；注意马甲本身是无袖的——不要给马甲加袖子，袖子和袖子面料是内搭那一件的，"
                    "马甲的袖洞要看得见，不能把马甲改成带袖的外套或假两件；"
                    "马甲的领口、门襟、纽扣/拉链、下摆要按参考图完整可见，不要被内搭、包带或围巾挡住；"
                    "其他衣物和配饰只用黑、白、米、灰、驼这类低饱和中性色，不要和商品撞色；"
                    "近景特写时只约束画面里能看到的部分。")
WARDROBE_VEST_EN = ("Styling: the vest is the outermost layer over a plain neutral long-sleeve top; "
                    "sleeves cover every visible arm, no bare upper arms. The vest itself is SLEEVELESS — do not "
                    "add sleeves to the vest and do not turn it into a sleeve-attached or fake-two-piece garment; "
                    "the sleeves belong to the inner top and the vest armholes stay visible. Keep the vest collar, "
                    "placket, buttons/zipper and hem fully visible as in the reference; other items in muted "
                    "neutrals; for close-up crops only what is in frame applies.")

# 冬季马甲的「冲突指令」：场景轴或附加词里出现这些就必须中和，否则和上一条穿搭约束打架。
SLEEVELESS_RE = re.compile(r"无袖|露臂|裸臂|露(?:出)?(?:上)?手臂|吊带|抹胸|背心式|"
                           r"sleeveless|strapless|bare arms?|off[- ]shoulder", re.IGNORECASE)


def is_bottom_product(title: str) -> bool:
    """商品是不是下装（裤/半身裙）——提示词要换一套「看得见下半身」的说法。"""
    from . import scene_planner

    return scene_planner.is_bottom(str(title or ""))


def has_motif_product(title: str) -> bool:
    """商品是不是「带散点图案」（提花/绣/印花/卡通/撞色…）：参考图多半只有正面。"""
    from . import scene_planner

    return scene_planner.has_motif(str(title or ""))


# 下装锁定段（2026-12-21）：原来照抄上衣那套「领口/门襟/纽扣/袖口/下摆」，裤子根本没这些部位，
# 机位还排到半身/过肩/领口特写 → 出来的图几乎看不见裤子。这里换成腰头/裤长/裤腿/裤脚/口袋，
# 并且明写「必须全身入镜、从腰头到裤脚完整可见」。
PRODUCT_LOCK_BOTTOM_ZH = (
    "商品锁定：下装必须就是参考图里这一条{features_zh}。颜色、图案及其位置、腰头、长度、"
    "裤腿或裙摆的廓形、裤脚/下摆、口袋、门襟拉链或纽扣都和参考图一致；不要改款、不要改色、"
    "不要换图案、不要挪动细节位置，不要自己加 logo、花纹、腰带或破洞；不要改材质"
    "（牛仔不要画成呢料、毛呢不要画成针织）、不要加减任何部件；"
    "参考图没拍到的部位（背面、里侧）按同一颜色、同一面料延续，不要自己加拼色块、横向拼接或口袋，"
    "也不要自己补图案、印花、刺绣或 logo；商品结构一处都不能动。"
)
PRODUCT_LOCK_BOTTOM_EN = (
    "The bottoms must be exactly the reference item{features_en}: keep the colour, the pattern and its "
    "placement, the waistband, the length, the leg or skirt silhouette, the hem, the pockets and the "
    "placket/zip identical; do not redesign, recolour or change the fabric, and do not add a belt, "
    "rips, logos or patterns. Unseen surfaces (back, inside) continue in the same colour and fabric — "
    "no invented panels, yokes or pockets."
)
# 下装额外要求：全身入镜（否则模型按半身机位把裤子裁掉）
BOTTOM_FRAMING_ZH = ("下装是主角：必须全身入镜，从腰头到裤脚/裙摆完整可见，"
                     "不要裁到膝盖、不要只拍上半身，镜头不能切掉脚。")
BOTTOM_FRAMING_EN = ("The bottoms are the subject: full-body framing, the whole garment visible from "
                     "waistband to hem — never crop at the knee, never show only the upper body. ")
# 下装的上衣约束（原来的「这件就是最外层、不要外套」对裤子不成立）
WARDROBE_BOTTOM_ZH = ("穿搭：上衣只用黑、白、米、灰、驼这类中性色纯色简单款，衣摆塞进腰头或短款不盖住腰头，"
                      "不要用长外套或长下摆盖住裤子；不要加腰带，不要用大包挡住裤腿；商品不能被任何东西遮挡。")
WARDROBE_BOTTOM_EN = ("Plain neutral top, tucked in or cropped so the waistband stays visible; "
                      "no long coat over it, no belt, no bag covering the leg.")
# 2026-12-30 运营 1093144440517：参考图是到小腿的阔腿裤，但画像把它写成了“长裤”，
# 同一请求里 2 张画成长裤、2 张照参考图画成七分裤。下装的 length 词不能由标题/画像硬写死，
# 商品锁定里的品类名先中和成“裤装/裙装”，再明确以参考图为准。
_BOTTOM_LENGTH_ZH = re.compile(r"九分裤|七分裤|五分裤|中裤|热裤|长裤|短裤|九分|七分|五分")
BOTTOM_LENGTH_LOCK_ZH = ("下装的长度、裤脚/裙摆位置完全看参考图：参考图到小腿就画到小腿，"
                         "是九分就画九分、是长裤就画长裤；不要根据文字里的品类名自行改长或改短。")
BOTTOM_LENGTH_LOCK_EN = ("The bottom's length and hem position must follow the reference image exactly: "
                         "if the reference ends at mid-calf, end at mid-calf; keep the exact cropped or "
                         "full length shown — never lengthen or shorten it because of a category word. ")


def neutralize_bottom_length(text: str, *, en: bool = False) -> str:
    """把画像里的下装长度词换成中性词，避免文字和参考图冲突（长度由新的锁定句管）。"""
    out = str(text or "")
    if not out:
        return out
    if en:
        out = re.sub(r"\b(?:long trousers|short trousers|long pants|short pants|cropped pants|"
                     r"capri pants|trousers|pants|shorts)\b", "bottoms", out, flags=re.IGNORECASE)
        return out
    out = _BOTTOM_LENGTH_ZH.sub("裤装", out)
    for old, new in (("中长裙", "裙装"), ("长裙", "裙装"), ("短裙", "裙装")):
        out = out.replace(old, new)
    return out


def allows_outerwear(title: str) -> bool:
    """商品本身是不是外套类（外套才允许人物身上出现外套/围巾这类季节痕迹）。"""
    return bool(OUTERWEAR_RE.search(str(title or "")))


def winter_vest(title: str) -> bool:
    """商品是不是冬季外穿或针织叠穿马甲（羽绒/棉/羊羔绒/针织/加厚…），见 scene_planner.vest_kind。"""
    from . import scene_planner

    return scene_planner.vest_kind(str(title or "")) == "winter"


def drop_sleeveless(text: str) -> str:
    """冬季马甲：把「无袖/裸臂/吊带」这类分句摘掉，返回改写后的文本。"""
    if not text or not SLEEVELESS_RE.search(text):
        return text
    clauses = re.split(r"(?<=[，。；,;.\n])", str(text))
    kept = [clause for clause in clauses if not SLEEVELESS_RE.search(clause)]
    return "".join(kept).strip()


def wardrobe_rule(title: str) -> str:
    # 2026-12-21：下装（裤/裙）单独一套——「这件就是最外层、不要外套」对裤子不成立
    if is_bottom_product(title):
        return WARDROBE_BOTTOM_ZH + " " + WARDROBE_BOTTOM_EN
    if winter_vest(title):
        return WARDROBE_VEST_ZH + " " + WARDROBE_VEST_EN
    if allows_outerwear(title):
        return WARDROBE_OUTER_ZH + " " + WARDROBE_OUTER_EN
    return WARDROBE_TOP_ZH + " " + WARDROBE_TOP_EN


def product_lock_pair(features_en="", features_zh="", *, bottom=False):
    """商品锁定段的（中文, 英文）两半，超长时英文那半可以先丢（见 _fit_prompt）。"""
    en = str(features_en or "").strip()
    zh = str(features_zh or "").strip()
    if zh in ("单品",):
        zh = ""
    if bottom:
        return (PRODUCT_LOCK_BOTTOM_ZH.format(features_zh=f"（{zh or en}）" if (zh or en) else ""),
                PRODUCT_LOCK_BOTTOM_EN.format(features_en=f" ({en})" if en else ""))
    return (PRODUCT_LOCK_ZH.format(features_zh=f"（{zh or en}）" if (zh or en) else ""),
            PRODUCT_LOCK_EN.format(features_en=f" ({en})" if en else ""))


def product_lock(features_en="", features_zh="", *, bottom=False):
    """拼商品锁定段。没有特征时也保留「与参考图一致」的要求（只是少了括号里的描述）。

    bottom=True（裤/裙）：换成腰头/裤长/裤腿/裤脚/口袋那套说法——原来照抄上衣的
    「领口/门襟/纽扣/袖口/下摆」，裤子根本没这些部位（2026-12-21）。

    2026-12-22 修正（运营指出问题）：「领口/门襟/纽扣/袖口/下摆等细节都和参考图一致」是
    **一致性约束**，不是让模型加东西；把它里面的「门襟/纽扣」删掉，万一标题没写「扣」
    （has_placket 判成套头款）而参考图其实有扣子，就等于把「有扣子要保持原样」这条约束抹了。
    所以这句一个字不删；防「私自加扣子」改成 NO_EXTRA_PARTS_ZH/EN 的条件句：
    参考图有就一颗不少地照原样，参考图没有才不许加（2026-12-22）。
    """
    zh, en = product_lock_pair(features_en, features_zh, bottom=bottom)
    return zh + " " + en


def _split_bilingual(text):
    """把 wardrobe_rule() 那种「中文。 English.」一段拆成（中文, 英文）。"""
    text = str(text or "")
    if not text:
        return "", ""
    match = re.search(r"[A-Za-z]", text)
    if not match:
        return text, ""
    return text[:match.start()].rstrip(), text[match.start():].strip()


def _fit_prompt(segments, limit=None):
    """拼最终 prompt，并保证长度不超过 jimeng_image.PROMPT_LIMIT。

    segments 是 [(优先级, 文本)]：0 = 必须留（中文主指令、商品一致性约束、场景、否定清单、附加词），
    >0 = 重复的英文块，超长时先丢，数字越大越先丢（英文肤质 5 → 英文穿搭 4 → 英文防加件 3 →
    英文商品锁定 1；英文商品锁定和中文那段是同一件事，所以它留到最后）。

    原来超长时是 jimeng_image 直接把整条尾巴砍掉，最后那段中文否定清单
    （不要文字/logo/促销贴图）会被截没——2026-12-21 就是这么丢的。
    只有全部必留块还超长才截尾（正常不会）。
    """
    from . import jimeng_image

    limit = limit or getattr(jimeng_image, "PROMPT_LIMIT", 3000)
    keep = [(priority, part) for priority, part in segments]
    while True:
        text = "".join(part for _, part in keep)
        if len(text) <= limit:
            return text
        droppable = [i for i, (priority, part) in enumerate(keep) if priority > 0 and part]
        if not droppable:
            return text[:limit]
        # 先丢优先级数字最大的；同级从后往前丢
        worst = max(droppable, key=lambda i: (keep[i][0], i))
        keep.pop(worst)


def _features_for(item_row, product_id, shop_id=""):
    """取这件商品的特征（英文, 中文），给商品锁定段用。拿不到就返回空串，不挡出图。"""
    features_en = features_zh = ""
    try:
        meta = json.loads((item_row["product_meta"] if item_row is not None else "") or "{}")
        features_en = str(meta.get("features") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    try:
        profile = _local_profile(product_id, shop_id)
        features_zh = str(profile.get("features_zh") or "").strip()
        features_en = features_en or str(profile.get("features_en") or "").strip()
    except Exception:  # noqa: BLE001
        pass
    return features_en, features_zh


# 面部油光（2026-12-21 运营反馈：模特脸上有明显油光/反光点）。
# 原来只有一句「不要塑料油光肤质」，太笼统；油光要写成「正面目标（哑光干爽）+ 具体部位」才压得住：
# 额头/鼻梁/鼻头/颧骨/下巴 是画面里最容易出现镜面高光的位置。
# 另外很多篇是双参考（参考图 B 是模特图），油光很可能是从 B 直接抄过来的，所以还要写明别照搬。
SKIN_MATTE_ZH = ("脸部是哑光干爽的妆面，像扑了散粉：额头、鼻梁、鼻头和颧骨、下巴不许有油光、汗光或湿润的高光点，"
                 "不要水光肌、不要光泽肌。")
SKIN_MATTE_EN = ("Matte, dry skin on the face: no oily shine, sweat glow or wet highlights on the forehead, "
                 "nose, cheekbones or chin; powder-matte makeup, not dewy or glass skin. ")
SKIN_REF_ZH = "参考图 B 只借脸型、发型、体型和年龄；脸上的油光不要照搬。"
SKIN_REF_EN = "Reference B is not a skin reference — do not copy any shine from it. "

PERSONA_SENTENCE = {
    "cn": ("模特是 20 多岁、身材纤细匀称的年轻中国女性，不要丰腴、不要中年感。",
           "Slim young Chinese woman in her twenties, unretouched skin with pores, "
           "no skin smoothing or beauty filter. "),
    "eu": ("模特是 20 多岁、身材纤细匀称的年轻欧美女性，不要丰腴、不要中年感。",
           "Slim young European woman in her twenties, natural skin texture with visible pores, "
           "no skin smoothing or beauty filter. "),
    "from_reference": ("人物（脸、发型、体型、年龄）按参考图 B，不要换模特、不要改脸型发型。",
                       "The person (face, hair, build, age) must match reference image B; do not swap the model. "),
}
# 场景层写死的「一位年轻中国女性」：用 B 定人物时要把人物那一段摘掉，只留动作和机位
SCENE_PERSON_EN = re.compile(
    r"a young Chinese woman in her twenties with [^.]*?\bvibe\b", re.IGNORECASE)
SCENE_PERSON_ZH = re.compile(r"一位[^，。]*?风格的年轻女性")


def scene_without_person(text: str) -> str:
    """把场景里写死的人物描述换成「参考图 B 那位模特」，动作/机位/背景照旧。"""
    text = SCENE_PERSON_EN.sub("the same model as reference image B", str(text or ""))
    return SCENE_PERSON_ZH.sub("参考图 B 里那位模特", text)


def build_prompt(run_id, product_id, idx, style, scene, style_extra="", *,
                 features_en="", features_zh="", wardrobe="", vest=False,
                 persona="cn", person_from_reference=False, dual_reference=False,
                 product_title=""):
    """拼出发给即梦的那句 prompt（场景句 + 摄影说明/质感 + 否定清单 + style_extra）。

    单独抽出来是为了能**离线断言 prompt 由哪几块组成**（tools/verify_prompt.py）。
    2026-12-08 那次改 prompt 是整段替换：模特款的 9 条质感词（Look: …）就这么没了，
    814 篇受影响、两个月没人发现 —— 所以组成必须能被机械检查，不能靠眼睛看。

    vest=True（冬季或针织马甲）时，场景句和 style_extra 里的「无袖/裸臂/吊带」分句会被摘掉：
    那类指令和「长袖内搭、袖子盖住手臂」的穿搭约束互相打架。
    person_from_reference=True（有合格 B）：人物按 B 定，场景层和拼接层里的固定人物描述全部摘掉；
    persona（cn / eu）只在没有 B、靠提示词生成模特时才生效；dual_reference=True 时明确 A/B 分工。
    """
    from . import scene_planner

    prompt = str((scene or {}).get("en") or (scene or {}).get("zh") or "").strip()
    if not prompt:
        raise RuntimeError("场景为空，无法出图")
    # 2026-12-19：场景里「抬手整理帽子 / touch her hat」会让模型给人物戴帽子（1101705636250
    # 浅蓝棒球领棉服连着两次重出图都带帽）。商品标题里没有「帽」就把这个动作换成撩头发：
    # 生成新场景时 batch_axes 已经不排这条动作，这里再兜一层老批次已落库的场景。
    prompt = scene_planner.sanitize_headwear(prompt, product_title)
    # 2026-12-21：下装（裤/裙）——老场景里的「半身/过肩/领口特写/袖口特写」换成看得见裤子的说法
    prompt = scene_planner.sanitize_bottom(prompt, product_title)
    # 2026-12-22：套头款没有门襟——老场景里的「领口与门襟特写」换成「领口与肩线特写」
    prompt = scene_planner.sanitize_placket(prompt, product_title)
    # 标题能确定是套头款（无开衫/外套/衬衫/扣/拉链等词）时，明确禁止改成开衫。
    pullover = bool(str(product_title or "").strip()) and not scene_planner.has_placket(product_title)
    # 2026-12-30 运营：背对镜头是允许的姿势（过肩/侧后方/镜面都保留），不再改写成正面机位；
    # 由商品锁定段 + ONLY_FRONT_PLAIN 约束「正面印花只留在正面、后背素面」。
    # 2026-12-22：老场景里动作点名的道具现场没有（电梯里整理衣架、公交上靠着柜台、
    # 快递柜旁落座户外椅……）→ 换成不挑地方的动作；
    # 老场景里「房间专属」的光线和当季痕迹（空调房/暖气/落地灯/窗帘）→ 按地点换掉
    # （运营：「电梯里面你自己动动脑子，怎么会有这种空调呢？」——重出同一篇时场景句是原文照抄的）
    if isinstance(scene, dict):
        place_zh = scene_planner.place_zh_of((scene.get("axes") or {}).get("location") or "")
        prompt = scene_planner.sanitize_action_props(prompt, place_zh)
        prompt = scene_planner.sanitize_place_fixtures(prompt, place_zh)
    # 2026-12-23：动作会把商品画错（套头款「整理衣襟」画出门襟扣子、非长袖「推袖子」变短袖、
    # 长款「蹲下」露腿、走路配半身机位出顺拐）→ 按商品换掉
    bottom = is_bottom_product(product_title)
    if bottom:
        # 下装画像里的「长裤/短裤/trousers」可能和参考图的实际裤长冲突，先中和掉。
        features_zh = neutralize_bottom_length(features_zh)
        features_en = neutralize_bottom_length(features_en, en=True)
    has_zip = (any("拉链" in str(value or "") for value in (product_title, features_zh))
               or "zip" in str(features_en or "").lower())
    # 2026-12-23：蹲下/坐下这类动作会让下半身入镜；没写清楚下身，模型就画光腿
    # （1089832261643 中长款毛呢大衣蹲下系鞋带 → 光腿）。裙装/下装不补（它们本来就露腿）
    # 注意：要在 sanitize_actions 之前判断——蹲下被替换成别的动作后，画面也可能还是会拍到腿
    legs_guard = (not bottom and not any(word in str(product_title or "") for word in ("连衣裙", "裙"))
                  and any(word in prompt for word in ("蹲下", "坐下整理", "坐在", "落座", "台阶上坐",
                                                      "crouch", "sits down", "takes a seat", "squat")))
    prompt = scene_planner.sanitize_actions(prompt, product_title)
    # 2026-12-29：不只是标题带图案词的款 → 所有模特款都加「没拍到背面就素面」的尾部约束（标题不可靠，
    # 1097360813803「简约圆领毛衣」实物正面有雏菊+字母印花却不在图案词表里）。
    motif = scene_planner.has_motif(product_title) or style == "model"
    if vest:
        prompt = drop_sleeveless(prompt) or prompt
        style_extra = drop_sleeveless(style_extra)
    if person_from_reference:
        prompt = scene_without_person(prompt)
    if style == "model":
        # 质感词：和静物款同一套稳定散列，同一篇重启前后抽到同一条
        look_seed = hashlib.sha256(f"{run_id}|{product_id}".encode("utf-8")).hexdigest()
        look_index = (int(look_seed[:8], 16) + max(0, idx - 1)) % len(MODEL_LOOKS)
        # 2026-12-29：按当篇的光线/机位跳过会打架的 Look（从 hash 起点往后找第一条兼容的，仍然确定性）
        axes = ((scene or {}).get("axes") or {}) if isinstance(scene, dict) else {}
        light_en = str(axes.get("light") or "")
        camera_en = str(axes.get("camera") or "")
        if not light_en:
            for zh, en in scene_planner.LIGHTS:
                if en in prompt:
                    light_en = en
                    break
            else:
                for rows in scene_planner.SEASON_LIGHTS.values():
                    for zh, en in rows:
                        if en in prompt:
                            light_en = en
                            break
                    if light_en:
                        break
        if not camera_en:
            for zh, en in scene_planner.CAMERAS:
                if en in prompt:
                    camera_en = en
                    break
        look = MODEL_LOOKS[look_index]
        for step in range(len(MODEL_LOOKS)):
            candidate = MODEL_LOOKS[(look_index + step) % len(MODEL_LOOKS)]
            if look_fits_scene(candidate, light_en, camera_en):
                look = candidate
                break
        persona_zh, persona_en = PERSONA_SENTENCE[
            "from_reference" if person_from_reference else (persona if persona in PERSONA_SENTENCE else "cn")]
        reference_line = ""
        if dual_reference:
            # 2026-12-21 压缩：原来这一句 426 字，把款式/材质/领型/门襟/纽扣/袖型/下摆又抄了一遍，
            # 紧接着的商品锁定段已经逐项写了同样的事（还带中英文），压成只讲「A 管商品、B 管人」。
            # 腾出来的字数是给面部哑光、未见部位规则用的：整条 prompt 超过上限会被截尾
            # （jimeng_image.PROMPT_LIMIT：2026-12-21 从 2000 提到 2600，12-22 提到 3000）。
            reference_line = (
                "两张参考图分工固定：参考图 A 是商品图（白底图或实拍图），**只**用于锁定商品；"
                "参考图 B 是模特图，**只**用于锁定人物——脸、发型、体型、年龄，把 B 里那位模特换到新场景里。"
                "Reference A (product shot) defines the GARMENT ONLY; "
                "Reference B (model shot) defines the PERSON ONLY — face, hair, build, age. ")
        elif person_from_reference:
            reference_line = "人物按参考图 B（脸、发型、体型、年龄），商品按参考图还原。"
        # 按最终场景文本打光。场景规划的原始轴可能和最终文本不同。
        source_line = ("" if dual_reference else
                       ("参考图只用于还原商品，不沿用参考图的人物、背景或灯光。"
                        if person_from_reference else
                        "参考图只用于还原商品的版型、颜色、面料和工艺，"
                        "不沿用参考图的人物、背景或灯光。"))
        wardrobe_zh, wardrobe_en = _split_bilingual(wardrobe)
        lock_zh, lock_en = product_lock_pair(features_en, features_zh, bottom=bottom)
        # 2026-12-22：按优先级拼。**中文块（含商品一致性约束）一定留**；超长时先丢重复的英文块，
        # 而不是让 jimeng_image 把尾巴（否定清单/场景附加词）砍掉——双参考 + 穿搭那类本来就顶到 2700。
        segments = [
            (0, "真人穿着参考款的生活照。"
                f"Look: {look}。"
                + source_line
                + reference_line
                + "场景、光线、机位、动作和整体风格全部按下面这段文字执行，不要照抄参考图的背景。"
                  "按下方场景描述的机位和取景拍摄，默认用手机主摄 1× 随手拍，"
                  "保留自然景深、真实肤质和面料纹理。"
                # 2026-12-17 运营反馈：模特太丰腴、有中年感；脸部磨皮严重
                + persona_zh
                + "皮肤像原相机直出，看得到毛孔和细小瑕疵，不要磨皮、美颜、网红脸。"
                # 2026-12-21 面部油光：正面写「哑光干爽 + 具体部位」，代替原来那句笼统的「不要塑料油光肤质」
                + SKIN_MATTE_ZH
                + (SKIN_REF_ZH if person_from_reference else "")
                # 2026-12-19：同一篇 4 张（同 prompt 同参考图）里有的脸自然、有的像锐化过。
                # 除了模型采样本身，2K 分辨率会放大「锐而干净」的观感，这里把反过度锐化写进提示词。
                # 2026-12-21：上限从 2000 提到 2600 之后，老那句「不要塑料油光肤质」放回来做同向加强
                # （它和「哑光干爽」不冲突，一个说不要什么、一个说要什么）。
                + "不要过度锐化、不要 HDR 或高对比滤镜、不要塑料油光肤质；脸的细节不要比画面其他地方更锐，"
                  "皮肤过渡要柔和自然。"),
            # 丢的先后：商品锁定英文（和中文那段是同一件事，最长）→ 人物描述英文（中文 persona 已在）
            # → 英文肤质细则 → 反锐化/禁油光英文句 → 英文穿搭 → 英文防加件
            (8, persona_en),
            (7, (SKIN_REF_EN if person_from_reference else "") + SKIN_MATTE_EN),
            (6, "No over-sharpening, no HDR or high-contrast filter, no plastic or oily skin; "
                "the face must not look crisper than the rest of the frame. "),
            (0, "用场景里已有的光源照亮人物和衣服，让脸、衣服和周围物件的受光方向、色温与阴影一致。"
                "阴天散射光下保留柔和阴影；如果场景有窗光，朝窗一侧较亮，背窗一侧自然暗下来。"
                "如果同时有暖色灯光，暖色集中在灯具附近。保留下巴、领口和褶皱的自然阴影，"
                "避免摄影棚式的正面补光。"),
            # 2026-12-21 下装：必须全身入镜（不加这句，半身机位就把裤子裁掉了）
            (0, BOTTOM_FRAMING_ZH if bottom else ""),
            (3, BOTTOM_FRAMING_EN if bottom else ""),
            (0, (" " + BOTTOM_LENGTH_LOCK_ZH) if bottom else ""),
            (3, (" " + BOTTOM_LENGTH_LOCK_EN) if bottom else ""),
            (0, lock_zh),
            (9, f" {lock_en}" if lock_en else ""),
            (0, f" {wardrobe_zh}" if wardrobe_zh else ""),
            (4, f" {wardrobe_en}" if wardrobe_en else ""),
            # 2026-12-23：蹲下/坐下时把下身写清楚，别画成光腿
            (0, (" " + LEGS_COVERED_ZH) if legs_guard else ""),
            (4, (" " + LEGS_COVERED_EN) if legs_guard else ""),
            (0, f"\n\n场景：{prompt}"),
        ]
    else:
        looks = (
            "手机随手拍，轻微噪点，不是棚拍",
            "胶片质感，颗粒感明显，轻微漏光",
            "生活抓拍，抓拍感强，允许轻微手抖",
            "干净的数码直出，锐度高，色彩克制",
            "前置摄像头自拍的轻微广角畸变",
            "旧手机拍的，肤色略暖，暗部有噪点",
            "长焦压缩感，主体边缘干净",
            "对焦略浅，前景轻微失焦",
            "高快门定格，布料褶皱清晰",
        )
        # 用稳定散列保留同一篇重启前后的静物质感。
        look_seed = hashlib.sha256(f"{run_id}|{product_id}".encode("utf-8")).hexdigest()
        look_index = (int(look_seed[:8], 16) + max(0, idx - 1)) % len(looks)
        lock_zh, lock_en = product_lock_pair(features_en, features_zh, bottom=bottom)
        segments = [
            (0, f"{prompt}\n\nRealistic casual snapshot of this exact product. "
                f"只拍商品本身，不出人，静物摆放. Look: {looks[look_index]}.\n" + lock_zh),
            (9, f" {lock_en}" if lock_en else ""),
            (0, (" " + BOTTOM_LENGTH_LOCK_ZH) if bottom else ""),
            (3, (" " + BOTTOM_LENGTH_LOCK_EN) if bottom else ""),
        ]
    segments += [
        # 2026-12-22：参考图有的部件一颗不少地保留，没有的才不许加（条件式，别删上面的一致性约束）
        (0, " " + NO_EXTRA_PARTS_ZH),
        (3, " " + NO_EXTRA_PARTS_EN),
        # 2026-12-22：图案款（正面有提花/绣/印花）——参考图只拍到正面时，背面是素面
        (0, " " + ONLY_FRONT_PLAIN_ZH if motif else ""),
        (3, " " + ONLY_FRONT_PLAIN_EN if motif else ""),
        (0, " " + PULLOVER_FRONT_ZH if pullover else ""),
        (3, " " + PULLOVER_FRONT_EN if pullover else ""),
        (0, " " + ZIP_LOCK_ZH if has_zip else ""),
        (3, " " + ZIP_LOCK_EN if has_zip else ""),
        (0, " Not a studio render, no text overlay, no watermark."
            # 即梦对中文否定指令跟随更稳，尤其是参考图里的促销贴图。
            "\n画面中不要出现任何文字、字母、品牌字样、logo、价格、折扣标签、"
            "促销贴纸、横幅、水印、二维码；参考图里的促销信息一律不要画进结果，"
            "只还原商品本身的款式、颜色、面料和工艺细节。"),
    ]
    if style_extra:
        segments.append((0, f"\n{style_extra}"))
    return _fit_prompt(segments)


def _plan_replacement_scene(connection, run, identity, revision, previous_prompt):
    """搜推判为劣质 AI 后，为补图另选一整套场景。"""
    from . import scene_planner

    run_id, product_id, idx = identity
    item = connection.execute(
        "SELECT scenes FROM buyershow_items WHERE run_id=? AND product_id=?",
        (run_id, product_id)).fetchone()
    scenes = json.loads(item["scenes"] or "[]") if item else []
    history = [previous_prompt or ""]
    for scene in scenes:
        history.extend([scene.get("en") or "", scene.get("zh") or "",
                        (scene.get("axes") or {}).get("location") or ""])
    used = "\n".join(history).casefold()

    profile = _local_profile(product_id, run["shop_id"])
    season = scene_planner.season_of(profile.get("title") or "", when=run["run_created_at"])
    seed = f"{run_id}|{product_id}|{idx}|{revision}"
    axes = scene_planner.batch_axes(12, count=3, style=run["style"], season=season, seed=seed,
                                    outerwear_ok=allows_outerwear(profile.get("title") or ""),
                                    heavy_outer=scene_planner.is_heavy_outerwear(profile=profile),
                                    title=profile.get("title") or "")
    chosen = next((axis for axis in axes if axis["location_en"].casefold() not in used
                   and axis["location_zh"] not in used), axes[0])
    return scene_planner.plan(profile, 1, style=run["style"], seed=seed, axes=[chosen])["scenes"][0]


def _finish_replacement(connection, identity, plan, keys, archive_dir=""):
    """整套准备好才切换。正常生成和重启恢复走同一条路径。"""
    row = connection.execute(
        "SELECT regen_plan, soutui_detail FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        identity).fetchone()
    if not row or not plan or json.loads(row["regen_plan"] or "{}") != plan:
        return False
    detail = json.loads(row["soutui_detail"] or "{}")
    if detail.get("images"):
        replaced = {str(i + 1) for i in plan["slots"]}
        remaining = {k: v for k, v in detail["images"].items() if k not in replaced}
        reason = "；".join(f"第 {k} 张{v}" for k, v in remaining.items())
        detail = {"reason": reason or "已补图，待重新自检", "images": remaining}
    # 搜推保留上次发布结果，清除已换掉的旧角标和图片空间缓存。
    return connection.execute(
        "UPDATE buyershow_posts SET status='generated', image_keys=?, image_revision=?, regen_plan='',"
        " error='', updated_at=?, archive_dir=?, space_keyword='', space_rpa='', space_state='', pick=NULL,"
        " publish=CASE WHEN publish='published' THEN publish ELSE 'pending' END, soutui_detail=?"
        " WHERE run_id=? AND product_id=? AND idx=? AND regen_plan=?",
        (json.dumps(keys), plan["id"], _now(), archive_dir,
         json.dumps(detail, ensure_ascii=False) if detail else "", *identity, row["regen_plan"])).rowcount == 1


REFERENCE_COPY_MAE = 15.0


def _reference_similarity(path, references):
    """成品与输入参考图的平均像素差；越低越像原图泄露。

    2026-12-29：1078050608644-p3-4 与锁定的参考图 B 差 7.75（正常生成图同业是 84–100），
    即梦把参考图原样放大后混进了 4 张里；两天的批各查到 1 张这种原图泄露。
    """
    from PIL import Image, ImageChops, ImageOps, ImageStat

    def load(value):
        try:
            target = Path(str(value))
            if not target.is_file():
                return None
            with Image.open(target) as source:
                return ImageOps.exif_transpose(source).convert("RGB").resize((256, 342))
        except (OSError, ValueError):
            return None

    image = load(path)
    if image is None:
        return 999.0
    best = 999.0
    for reference in references or []:
        other = load(reference)
        if other is None:
            continue
        difference = ImageChops.difference(image, other)
        best = min(best, sum(ImageStat.Stat(difference).mean) / 3)
    return best


def _run_jimeng_post(connection, run_id, product_id, idx, input_source):
    """新篇生成四张，重出只请求需要替换的图位。"""
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    item = connection.execute(
        "SELECT * FROM buyershow_items WHERE run_id=? AND product_id=?",
        (run_id, product_id)).fetchone()
    if run is None or item is None:
        return
    identity = (run_id, product_id, idx)
    post = connection.execute(
        "SELECT image_keys, regen_plan FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        identity).fetchone()
    plan = json.loads(post["regen_plan"] or "{}")
    slots = plan["slots"] if plan else list(range(4))
    keys = json.loads(post["image_keys"]) if plan else [""] * 4
    scenes = json.loads(item["scenes"] or "[]")
    scene = plan.get("scene") or (scenes[min(idx, len(scenes)) - 1] if scenes else {})
    gen = gen_settings(connection)
    features_en, features_zh = _features_for(item, product_id, str(run["shop_id"] or ""))
    wardrobe = ""
    title = ""
    try:
        title = str(_local_profile(product_id, str(run["shop_id"] or "")).get("title") or "")
    except Exception:  # noqa: BLE001 - 拿不到标题按「不是外套」处理
        title = ""
    if str(run["style"] or "") == "model":
        wardrobe = wardrobe_rule(title)
    vest = winter_vest(title) if str(run["style"] or "") == "model" else False
    # 参考图：批次锁定的 A（定商品）/ B（定人物）；旧批次没有 locked 就沿用老的单图。
    locked = _item_reference(item)
    mode = reference_mode(connection)
    a_ref = (locked.get("a") or {})
    b_ref = (locked.get("b") or {}) if locked else {}
    reference_source = str(a_ref.get("local") or a_ref.get("url") or "") or input_source
    person_source = str(b_ref.get("local") or b_ref.get("url") or "") if b_ref else ""
    model_style = str(run["style"] or "") == "model"
    # 双参考是常态：A=白底图锁商品、B=模特图锁人物；没有 B 才退回「只传 A + 生成人物」。
    # 绝不单传模特图（那样商品会被画改，见 1085102977848 的 P0）。
    use_dual = mode != "product" and bool(person_source) and model_style
    use_person_ref = use_dual
    persona = persona_of(connection, run_id, product_id, idx) if (model_style and not use_dual) else ""
    if model_style:
        connection.execute(
            "UPDATE buyershow_posts SET persona=? WHERE run_id=? AND product_id=? AND idx=?",
            (persona or "from_reference_b", run_id, product_id, idx))
    full_prompt = build_prompt(run_id, product_id, idx, run["style"], scene,
                               gen["style_extra"], features_en=features_en, features_zh=features_zh,
                               wardrobe=wardrobe, vest=vest, persona=persona or "cn",
                               person_from_reference=use_person_ref, dual_reference=use_dual,
                               product_title=title)
    # 原样落库：核对/复现这张图到底用了哪句 prompt 时直接查库，不信手抄代码
    try:
        connection.execute(
            "UPDATE buyershow_posts SET image_prompt=?, updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            (full_prompt[:4000], _now(), run_id, product_id, idx))
        connection.commit()
    except sqlite3.OperationalError:
        pass
    folder = jimeng_image.make_run_dir(run_id)

    def _series():
        """主图登记 → 图生图 → 逐张下载；整段在即梦锁里跑，避免状态冲突。"""
        project = imagegen_project_id(connection)
        goods_source = reference_source or input_source
        if use_dual and person_source:
            # A=白底商品图（锁商品），B=模特图（锁人物）—— 两张都传，顺序固定
            refs = [jimeng_image.upload_reference(goods_source, project=project, name=f"{product_id}-{idx}-A"),
                    jimeng_image.upload_reference(person_source, project=project, name=f"{product_id}-{idx}-B")]
        else:
            # 只传白底商品图；没有 B 时人物由提示词 + 店铺人物权重决定
            refs = [jimeng_image.upload_reference(goods_source, project=project, name=f"{product_id}-{idx}-A")]
        resource = refs[0]
        result = jimeng_image.generate(full_prompt, resource, count=len(slots),
                                       title=f"{product_id} p{idx}", project=project,
                                       model=gen["model"], ratio=gen["ratio"],
                                       resolution=gen["resolution"], refs=refs)
        resources = result["resource_ids"]
        if len(resources) != len(slots):
            raise RuntimeError(f"即梦产出 {len(resources)} 张（需要 {len(slots)} 张），未替换原图")
        saved = []
        revision = f"-r{plan['id']}" if plan else ""
        for slot, rid in zip(slots, resources):
            destination = folder / f"{product_id}-p{idx}{revision}-{slot + 1}.jpg"
            # 上一轮失败留下的同名文件会让 CLI 报
            # 「The request conflicts with the current state. The download destination already exists」
            if destination.exists():
                try:
                    destination.unlink()
                except OSError:
                    pass
            one = jimeng_image.download(rid, destination, project=project)
            # 2K 图回来是 png：落库前统一转 jpg，避免一批里 png/jpg 混着
            one["path"] = _as_jpeg(one.get("path"))
            saved.append(one)
        return saved

    # 补图过程中下载失败不能再次提交计费请求。
    saved_list = _jimeng_call(_series, attempts=1) if plan else _jimeng_call(_series)
    # 2026-12-29：拒绝「原图回传」。只重生成一次；仍有原图泄露就停下，不把参考图当成品发出去。
    reference_paths = [str(item) for item in (reference_source, person_source)
                       if item and Path(str(item)).is_file()]
    if reference_paths and any(_reference_similarity(saved["path"], reference_paths)
                               <= REFERENCE_COPY_MAE for saved in saved_list):
        if plan:
            raise RuntimeError("补图产出与参考图几乎相同（原图回传），已停止，未采用")
        db.log(connection, str(run.get("shop_id") or ""), "local", "买家秀 · 即梦原图回传",
               "重生成", detail=f"商品 {product_id} 第 {idx} 篇：有一张成品与参考图几乎相同，自动重出一次")
        saved_list = _jimeng_call(_series, attempts=1)
        if any(_reference_similarity(saved["path"], reference_paths)
               <= REFERENCE_COPY_MAE for saved in saved_list):
            raise RuntimeError("即梦产出仍有一张与参考图几乎相同（原图回传），已停止，未采用")
    # 2026-12-30：有正面提花/印花商品的背身图，提示词拦不住模型把正面图案复制到后背。
    # 只看参考图 A 与成品是否出现大量同源几何匹配；命中就整篇重出一次，仍命中停止发布。
    from . import generation_reference as motif_guard
    from . import scene_planner
    if (has_motif_product(title) and scene_planner.is_backview_scene(scene)
            and reference_source and Path(str(reference_source)).is_file()):
        def copied_to_back(images):
            return any(motif_guard.motif_inliers(saved["path"], reference_source)
                       >= motif_guard.MOTIF_BACK_INLIERS for saved in images)

        if copied_to_back(saved_list):
            if plan:
                raise RuntimeError("补图仍把正面图案复制到后背，已停止，未采用")
            db.log(connection, str(run.get("shop_id") or ""), "local", "买家秀 · 图案上后背",
                   "重生成", detail=f"商品 {product_id} 第 {idx} 篇：背身图把正面图案复制到后背，自动重出一次")
            saved_list = _jimeng_call(_series, attempts=1)
            if copied_to_back(saved_list):
                raise RuntimeError("即梦产出仍把正面图案复制到后背，已停止，未采用")
    for slot, saved in zip(slots, saved_list):
        relative = saved["path"].relative_to(jimeng_image.ROOT).as_posix()
        keys[slot] = f"local:{relative}"
    # 先把「已生成」落到盘上的 sidecar：写库失败（database is locked 等）也能认回来，
    # 不用再花一次即梦积分
    sidecar = folder / f"{product_id}-p{idx}.json"
    try:
        temp = sidecar.with_suffix(".tmp")
        temp.write_text(json.dumps(
            {"run_id": run_id, "product_id": product_id, "idx": idx, "image_keys": keys,
             "regen_plan": plan},
            ensure_ascii=False), encoding="utf-8")
        temp.replace(sidecar)
    except OSError:
        pass

    # 共享盘再存一份（目录：Ai\<年>\<月>月\<MMDD>\<款号>-<商品ID>\）；失败只记日志，不影响出图
    archive_info = {}
    try:
        from . import archive as archive_module
        shop_for_archive = str(run["shop_id"] or "")
        if not archive_module.style_code_for(connection, shop_for_archive, str(product_id)):
            # 归档目录是 <款号>-<商品ID>，没有款号就只能是裸商品 ID：
            # 顺手派一条「补款号」，采完再点「重排」/补归档就能用上正确前缀
            try:
                from . import engine as engine_module
                engine_module.enqueue_style_code_fetch(connection, str(product_id),
                                                      shop_for_archive, run_id)
            except Exception:  # noqa: BLE001
                pass
        local_paths = [jimeng_image.ROOT / key.split(":", 1)[1]
                       for key in keys if str(key).startswith("local:")]
        archive_info = archive_module.archive_images(
            connection, shop_id=shop_for_archive, product_id=str(product_id),
            paths=local_paths, run_id=run_id)
        if not archive_info.get("ok"):
            db.log(connection, shop_for_archive, "rpa", "买家秀 · 出图归档", "跳过",
                   detail=str(archive_info.get("error") or "未知原因")[:200])
    except Exception as error:  # noqa: BLE001
        archive_info = {"ok": False, "error": str(error)[:200]}

    def _mark_generated():
        if plan:
            _finish_replacement(connection, identity, plan, keys, str(archive_info.get("dir") or ""))
            connection.commit()
            return
        connection.execute(
            "UPDATE buyershow_posts SET status='generated', image_keys=?, error='', points=0,"
            " charged=0, updated_at=?, archive_dir=? WHERE run_id=? AND product_id=? AND idx=?",
            (json.dumps(keys), _now(), str(archive_info.get("dir") or ""), run_id, product_id, idx))
        connection.commit()

    _retry_locked(_mark_generated)


def recover_jimeng(connection, run_id=None):
    """把「图已落盘、但写库失败」的即梦篇认回来（sidecar JSON 兜底）。

    不清除 sidecar：重复调用是幂等的，只会补 status != generated 的篇。
    """
    ensure_tables(connection)
    if run_id:
        run_ids = [str(run_id)]
    else:
        run_ids = [row["run_id"] for row in connection.execute(
            "SELECT run_id FROM buyershow_runs WHERE provider='jimeng'"
            " ORDER BY created_at DESC LIMIT 20")]
    adopted = []
    for rid in run_ids:
        folder = jimeng_image.run_dir(rid)
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*-p*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                product_id = str(data.get("product_id") or "")
                idx = int(data.get("idx") or 0)
                keys = [str(key) for key in (data.get("image_keys") or [])]
            except (OSError, ValueError, TypeError):
                continue
            if not product_id or idx < 1 or len(keys) != 4:
                continue
            row = connection.execute(
                "SELECT status, regen_plan FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
                (rid, product_id, idx)).fetchone()
            if row is None or row["status"] == "generated":
                continue
            if row["regen_plan"]:
                # 上次生成留下的四张图和记录不代表本轮补图已经完成。
                if _finish_replacement(connection, (rid, product_id, idx), data.get("regen_plan"), keys):
                    adopted.append({"run_id": rid, "product_id": product_id, "idx": idx,
                                    "from": row["status"]})
                continue
            connection.execute(
                "UPDATE buyershow_posts SET status='generated', image_keys=?, error='', points=0,"
                " charged=0, updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                (json.dumps(keys, ensure_ascii=False), _now(), rid, product_id, idx))
            adopted.append({"run_id": rid, "product_id": product_id, "idx": idx,
                            "from": row["status"]})
        # 兜底②：没有 sidecar（老批次/写库失败还没落 sidecar）就看盘上 4 张图在不在
        for post in connection.execute(
                "SELECT product_id, idx, status FROM buyershow_posts"
                " WHERE run_id=? AND status<>'generated' AND regen_plan=''", (rid,)):
            product_id, idx = str(post["product_id"]), int(post["idx"])
            files = sorted(folder.glob(f"{product_id}-p{idx}-*"))
            if len(files) != 4:
                continue
            keys = []
            for path in files:
                try:
                    keys.append("local:" + path.relative_to(jimeng_image.ROOT).as_posix())
                except ValueError:
                    keys = []
                    break
            if len(keys) != 4:
                continue
            connection.execute(
                "UPDATE buyershow_posts SET status='generated', image_keys=?, error='', points=0,"
                " charged=0, updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                (json.dumps(keys, ensure_ascii=False), _now(), rid, product_id, idx))
            adopted.append({"run_id": rid, "product_id": product_id, "idx": idx,
                            "from": post["status"]})
    if adopted:
        _backfill_archive(connection, adopted)
    return adopted


def _backfill_archive(connection, adopted):
    """认回来的篇补归档：没有 archive_dir 的补一次（共享盘不通只记日志）。"""
    from . import archive as archive_module

    for item in adopted:
        row = connection.execute(
            "SELECT archive_dir, image_keys FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (item["run_id"], item["product_id"], item["idx"])).fetchone()
        if row is None or str(row["archive_dir"] or ""):
            continue
        try:
            keys = json.loads(row["image_keys"] or "[]")
        except (TypeError, ValueError):
            keys = []
        paths = [jimeng_image.ROOT / str(key).split(":", 1)[1]
                 for key in keys if str(key).startswith("local:")]
        paths = [path for path in paths if path.is_file()]
        if not paths:
            continue
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (item["run_id"],)).fetchone()
        try:
            info = archive_module.archive_images(
                connection, shop_id=str((run["shop_id"] if run else "") or ""),
                product_id=str(item["product_id"]), paths=paths, run_id=str(item["run_id"]))
        except Exception:  # noqa: BLE001
            continue
        if info.get("ok") and info.get("dir"):
            connection.execute(
                "UPDATE buyershow_posts SET archive_dir=?, updated_at=?"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (str(info["dir"]), _now(), item["run_id"], item["product_id"], item["idx"]))
    try:
        connection.commit()
    except Exception:  # noqa: BLE001
        pass


def _submit(connection, origin, token, run, item_row, post):
    scenes = json.loads(item_row["scenes"] or "[]")
    copies = json.loads(item_row["copies"] or "[]")
    idx = int(post["idx"])
    scene = scenes[idx - 1] if len(scenes) >= idx else (scenes[-1] if scenes else {})
    meta = json.loads(item_row["product_meta"] or "{}")
    copy_item = copies[(idx - 1) % len(copies)] if copies else {}
    body = {
        "client_request_id": post["req_id"],
        "mode": run["mode"],
        "input_oss_key": item_row["input_oss_key"],
        "aspect_ratio": run["aspect_ratio"] or ASPECT,
        "item_id": str(item_row["product_id"]),
        "post_index": idx,
    }
    if run["mode"] == "free":
        body["scene"] = str((scene or {}).get("en") or (scene or {}).get("zh") or "")
        body["style"] = run["style"]
        for key, field in (("features", "product_features"), ("wearer", "product_wearer"),
                           ("is_intimate", "product_is_intimate")):
            value = (meta or {}).get(key)
            if value not in (None, ""):
                body[field] = value
    # 建单也是一次 HTTP：先提交，别把写锁带进网络等待
    connection.commit()
    order = client.grid4(origin, token, body)
    connection.execute(
        "UPDATE buyershow_posts SET task_id=?, status='submitted', next_at=?, updated_at=?,"
        " submitted_at=COALESCE(NULLIF(submitted_at,''), ?),"
        " title=?, body=?, topics=? WHERE run_id=? AND product_id=? AND idx=?",
        (order["task_id"], (datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL)).isoformat(),
         _now(), _now(),
         str(copy_item.get("title") or "")[:60], str(copy_item.get("body") or "")[:1000],
         json.dumps(copy_item.get("topics") or [], ensure_ascii=False),
         run["run_id"], item_row["product_id"], idx))
    _charge(connection, run["run_id"], item_row["product_id"], idx,
            order.get("unit_points") or run["unit_points"] or 4)
    return order


def _poll(connection, origin, token, run, post):
    # 轮询也是 HTTP：先提交再查，避免每 5~10 秒一次的轮询反复占写锁
    connection.commit()
    result = client.task(origin, token, post["task_id"])
    run_id, product_id, idx = run["run_id"], post["product_id"], int(post["idx"])
    if result["status"] == "running":
        # 按「建单时间」算超时：updated_at 每轮都刷新，拿它算永远不到期
        started = _ts(post.get("submitted_at") or post.get("created_at"))
        waited = datetime.now(timezone.utc) - started
        if waited > timedelta(minutes=TASK_TIMEOUT_MIN):
            connection.execute(
                "UPDATE buyershow_posts SET status='unconfirmed', error=?, updated_at=? "
                "WHERE run_id=? AND product_id=? AND idx=?",
                (f"出图等待超过 {TASK_TIMEOUT_MIN} 分钟，结果待确认；不重建不换号重下",
                 _now(), run_id, product_id, idx))
            return {"status": "unconfirmed"}
        connection.execute(
            "UPDATE buyershow_posts SET next_at=?, updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            ((datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL)).isoformat(),
             _now(), run_id, product_id, idx))
        return {"status": "running"}

    if result["status"] == "done":
        keys = result["image_keys"]
        if len(keys) != 4:
            connection.execute(
                "UPDATE buyershow_posts SET status='failed', error=?, updated_at=? "
                "WHERE run_id=? AND product_id=? AND idx=?",
                (f"出图完成但不是 4 张（{len(keys)} 张）", _now(), run_id, product_id, idx))
            _charge(connection, run_id, product_id, idx, 0)
            return {"status": "failed"}
        charged = result.get("charged_points")
        _charge(connection, run_id, product_id, idx,
                charged if isinstance(charged, int) and charged >= 0
                else (run["unit_points"] or 4))
        connection.execute(
            "UPDATE buyershow_posts SET status='generated', image_keys=?, error='', updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            (json.dumps(keys), _now(), run_id, product_id, idx))
        return {"status": "generated"}

    connection.execute(
        "UPDATE buyershow_posts SET status='failed', error=?, updated_at=? "
        "WHERE run_id=? AND product_id=? AND idx=?",
        (result.get("error") or "出图失败", _now(), run_id, product_id, idx))
    _charge(connection, run_id, product_id, idx, 0)
    return {"status": "failed"}


def _follow_uploads(connection):
    """把「等上传」的篇跟上传任务回执对齐。"""
    rows = connection.execute(
        "SELECT * FROM buyershow_posts WHERE publish='uploading' AND space_rpa<>'' LIMIT 40").fetchall()
    for post in rows:
        job = connection.execute(
            "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (post["space_rpa"],)).fetchone()
        if job is None or job["status"] in ("queued", "claimed"):
            continue
        state = ""
        detail = ""
        try:
            payload = json.loads(job["result"] or "{}")
            state = str(payload.get("state") or "")
            detail = str(payload.get("message") or "")[:200]
        except json.JSONDecodeError:
            detail = "回执解析失败"
        good = job["status"] == "done" and state == "ok"
        connection.execute(
            "UPDATE buyershow_posts SET publish=?, space_state=?, error=?, updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            ("space_ready" if good else "upload_failed",
             job["status"], "" if good else detail or state or job["status"], _now(),
             post["run_id"], post["product_id"], post["idx"]))


def _enqueue_collect_once(connection, product_id, shop_id, run_id=""):
    """派一次「采集商品素材」，同一商品 COLLECT_COOLDOWN_MIN 分钟内不重复派。

    去重必须查 `rpa_queue` 而不是买家秀表：采集任务是引擎侧的动作，
    没有去重的话 tick 每隔几秒就会再开一次商品页。
    """
    from . import engine      # 延迟导入：engine 反过来 import buyershow，模块级导入会成环

    since = (datetime.now(timezone.utc) - timedelta(minutes=COLLECT_COOLDOWN_MIN)).isoformat(
        timespec="seconds")
    try:
        recent = connection.execute(
            "SELECT 1 FROM rpa_queue WHERE action='collect_product' AND created_at>=?"
            " AND payload LIKE ? LIMIT 1", (since, f'%"{product_id}"%')).fetchone()
    except sqlite3.OperationalError:
        recent = None
    if recent is not None:
        return False
    try:
        rpa_id, error = engine.enqueue_collect_materials(connection, product_id, shop_id,
                                                         run_id=run_id)
    except Exception:  # noqa: BLE001 —— 派不出去也不能把出图流水线带崩
        return False
    return bool(rpa_id) and not error


def _recover_missing_images(connection, run, items):
    """「没有主图」的篇自愈：本地已有素材 → 自动重排；还没有 → 派一次采集。

    建批时 15 个商品没采过素材，就会直接变成 60 篇失败——以前只能人工点
    「补采 + 重排失败篇」。这里做成闭环：采完 `data/browser-materials/<shop>/<商品>/`
    落盘，下一轮 tick 自己把篇放回 `new`，不用人管。
    返回是否有篇被重开（调用方据此重新读 items/posts）。
    """
    run_id = str(run.get("run_id") or "")
    shop = str(run.get("shop_id") or "")
    stuck = [str(product_id) for product_id, item in items.items()
             if not str(item.get("input_oss_key") or "")
             and MISSING_IMAGE_HINT in str(item.get("error") or "")]
    if not stuck:
        return False
    ready, missing = [], []
    for product_id in stuck:
        try:
            source = resolve_main_image(product_id, shop, reject_unusable=True)
        except client.PlatformError as error:
            for table in ("buyershow_items", "buyershow_posts"):
                connection.execute(
                    f"UPDATE {table} SET error=?, updated_at=? WHERE run_id=? AND product_id=?",
                    (str(error), _now(), run_id, product_id))
            continue
        (ready if source else missing).append(product_id)
    if ready:
        try:
            result = retry_missing(connection, run_id, picks_products=ready)
        except ValueError:
            return False
        if result.get("retried"):
            return True
    # 剩下还没素材的：派采集（冷却期内不会重复派）
    for product_id in missing:
        _enqueue_collect_once(connection, product_id, shop, run_id)
    return False


def _has_pending_collect(connection, run_id):
    """批次里还有篇在等素材，且对应采集任务仍在队列/执行中 → 先别把批次收掉。"""
    is_missing = connection.execute(
        "SELECT 1 FROM buyershow_items WHERE run_id=? AND COALESCE(input_oss_key,'')=''"
        " AND error LIKE ? LIMIT 1", (run_id, f"%{MISSING_IMAGE_HINT}%")).fetchone()
    if is_missing is None:
        return False
    since = (datetime.now(timezone.utc) - timedelta(minutes=COLLECT_COOLDOWN_MIN)).isoformat(
        timespec="seconds")
    return connection.execute(
        "SELECT 1 FROM rpa_queue WHERE action='collect_product'"
        " AND status IN ('queued','claimed') AND created_at>=? LIMIT 1", (since,)).fetchone() is not None


def regenerate_post(connection, run_id, product_id, idx, replace_indices=None, revision=None):
    """在原篇排队。图位从 0 开始，旧页面未传图位时优先补已标记的即梦图。"""
    ensure_tables(connection)
    identity = (run_id, str(product_id), int(idx))
    row = connection.execute(
        "SELECT p.*, r.provider, r.style, r.shop_id, r.created_at AS run_created_at"
        " FROM buyershow_posts p JOIN buyershow_runs r USING(run_id)"
        " WHERE p.run_id=? AND p.product_id=? AND p.idx=?", identity).fetchone()
    if row is None:
        raise ValueError("这篇不存在")
    if row["publish"] == "soutui_only":
        raise ValueError("合并篇仅用于搜推，请在原篇补图")
    if row["status"] != "generated" or (revision is not None and revision != row["image_revision"]):
        raise ValueError("出图状态已变化，请刷新后再操作")
    if row["publish"] in ("uploading", "guanghe_publishing") or connection.execute(
            "SELECT 1 FROM rpa_queue WHERE status IN ('queued','claimed') AND action IN ('soutui_image','content_publish')"
            " AND json_extract(payload,'$.buyershow.run_id')=?"
            " AND json_extract(payload,'$.buyershow.product_id')=?"
            " AND json_extract(payload,'$.buyershow.idx')=? LIMIT 1", identity).fetchone():
        raise ValueError("这篇正在上传或发布，请等执行结束再重出")
    detail = {}
    if row["provider"] == "jimeng" and row["soutui_status"] in ("failed", "selfcheck", "slot_full"):
        detail = json.loads(row["soutui_detail"] or "{}")
    flags = detail.get("images") or {}
    rejected = [i for i in range(4) if re.search(r"劣质\s*AI", flags.get(str(i + 1), ""), re.I)]
    slots = (rejected or list(range(4))) if replace_indices is None else replace_indices
    if (not isinstance(slots, list) or not slots
            or any(type(i) is not int or not 0 <= i < 4 for i in slots)
            or len(set(slots)) != len(slots)):
        raise ValueError("请选择有效的重出图位（第 1 至 4 张，不能重复）")
    slots = sorted(slots)
    if row["provider"] == "jimeng":
        keys = json.loads(row["image_keys"] or "[]")
        if len(keys) != 4:
            raise ValueError("原篇图片数量异常，请刷新后核对")
        for i, key in enumerate(keys):
            if i not in slots and (not key.startswith("local:") or not (jimeng_image.ROOT / key[6:]).is_file()):
                raise ValueError(f"第 {i + 1} 张原图缺失，请取消勾选后一并补图")
        plan_id = uuid4().hex[:12]
        replacement = {"id": plan_id, "slots": slots}
        if rejected or re.search(r"劣质\s*AI", detail.get("reason") or "", re.I):
            replacement["scene"] = _plan_replacement_scene(
                connection, row, identity, plan_id, row["image_prompt"])
        plan = json.dumps(replacement, ensure_ascii=False)
    else:
        if len(slots) != 4:
            raise ValueError("该批次为平台四图通道，不支持按张补图")
        plan = ""
    changed = connection.execute(
        "UPDATE buyershow_posts SET status='new', error='', next_at=NULL, regen_plan=?,"
        " image_keys=CASE WHEN ?='' THEN '[]' ELSE image_keys END,"
        " soutui_detail=CASE WHEN ?='' THEN '' ELSE soutui_detail END,"
        " points=0, charged=0, updated_at=? WHERE run_id=? AND product_id=? AND idx=?"
        " AND status='generated' AND image_revision=?",
        (plan, plan, plan, _now(), *identity, row["image_revision"]))
    if not changed.rowcount:
        raise ValueError("这篇已更新或已在排队，请刷新后再操作")
    connection.execute("UPDATE buyershow_runs SET status='running', updated_at=? WHERE run_id=?",
                       (_now(), run_id))
    _retry_locked(lambda: db.log(
        connection, "", "local", "买家秀 · 重出单篇", f"第{int(idx)}篇 {product_id}",
        detail=f"{run_id}：只重出第 {', '.join(str(i+1) for i in slots)} 张"))
    return {"run_id": run_id, "product_id": str(product_id), "idx": int(idx),
            "replace_indices": slots, "count": len(slots)}


def reset_orphan_jimeng(connection):
    """中台重启后收尾：把被重启打断的即梦篇标失败，不要干等 20 分钟超时。

    即梦出图是在中台进程的线程里跑 CLI 的，进程一退这条篇就永远等不到结果；
    平台后端通道不受影响（`submitted` 有远端 task_id，重启后照样能轮询），所以只动 jimeng。
    先把已经落盘的认回来（`recover_jimeng`），剩下的才判死。
    """
    ensure_tables(connection)
    try:
        recover_jimeng(connection)
    except Exception:  # noqa: BLE001
        pass
    rows = connection.execute(
        "SELECT p.run_id, p.product_id, p.idx FROM buyershow_posts p"
        " JOIN buyershow_runs r ON r.run_id=p.run_id"
        " WHERE p.status='generating' AND COALESCE(r.provider,'')='jimeng'").fetchall()
    for row in rows:
        connection.execute(
            "UPDATE buyershow_posts SET status='failed', error=?, updated_at=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            ("中台重启打断了这篇的即梦出图（图没下回来），重排失败篇即可重试", _now(),
             row["run_id"], row["product_id"], row["idx"]))
    if rows:
        db.log(connection, "", "local", "买家秀 · 重启收尾", "已标记失败",
               detail=f"{len(rows)} 篇即梦出图被重启打断，等重排")
    return len(rows)


def tick(connection):
    """推进所有 running 的买家秀批次；返回是否有活干（供调度线程决定等待时长）。"""
    ensure_tables(connection)
    try:
        _follow_uploads(connection)
    except Exception:  # noqa: BLE001
        pass
    runs = connection.execute(
        "SELECT * FROM buyershow_runs WHERE status='running' ORDER BY created_at LIMIT 4").fetchall()
    run_ids = {row["run_id"] for row in runs}
    for key in tuple(_COPY_JOBS):
        if key[0] not in run_ids:
            _discard_copy_job(key)
    _COPY_EXPIRED.difference_update({future for future in _COPY_EXPIRED if future.done()})
    if not runs:
        return False
    origin, token = _origin_token(connection)
    if not token:
        return False
    busy = False
    for run in runs:
        run = dict(run)
        # 即梦篇若图已落盘但写库失败过，先认回来再判进度
        if str(run.get("provider") or "") == "jimeng":
            try:
                recover_jimeng(connection, run["run_id"])
            except sqlite3.OperationalError:
                pass
        items = {row["product_id"]: dict(row) for row in connection.execute(
            "SELECT * FROM buyershow_items WHERE run_id=?", (run["run_id"],))}
        posts = [dict(row) for row in connection.execute(
            "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx",
            (run["run_id"],))]
        # ⓪ 缺主图的篇先自愈：素材到了就回到 new，还没到就（再）派一次采集
        try:
            if _recover_missing_images(connection, run, items):
                items = {row["product_id"]: dict(row) for row in connection.execute(
                    "SELECT * FROM buyershow_items WHERE run_id=?", (run["run_id"],))}
                posts = [dict(row) for row in connection.execute(
                    "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx",
                    (run["run_id"],))]
        except sqlite3.OperationalError:
            pass
        except Exception as error:  # noqa: BLE001 - 单步自愈出错不能拖停整条流水线
            LOGGER.warning("买家秀缺图自愈异常（本轮跳过）：%s: %s", type(error).__name__, error)
        in_flight = [post for post in posts if post["status"] in ("submitted", "generating")]
        # 只有平台后端下单的篇才走 task 轮询；即梦由独立线程自己收尾
        pollable = [post for post in in_flight if post["status"] == "submitted"]
        pending = [post for post in posts if post["status"] == "new"]
        active = [post for post in posts if post["status"] in ("new", "submitted", "generating")]
        if not active:
            # 还在等「采集商品素材」：别把批次收掉，采集落盘后会自动重排出图
            if _has_pending_collect(connection, run["run_id"]):
                busy = True
                continue
            _finish_run(connection, run)
            continue
        busy = True
        # ⓪ 即梦线程若挂了，别让篇永远卡在 generating
        for post in in_flight:
            if post["status"] != "generating":
                continue
            started = _ts(post.get("submitted_at") or post.get("updated_at"))
            if datetime.now(timezone.utc) - started > timedelta(minutes=TASK_TIMEOUT_MIN):
                connection.execute(
                    "UPDATE buyershow_posts SET status='failed', error=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=?",
                    (f"即梦生成超过 {TASK_TIMEOUT_MIN} 分钟未回，先记失败", _now(),
                     run["run_id"], post["product_id"], post["idx"]))
        # ① 轮询到期的在飞篇
        for post in pollable:
            if _ts(post.get("next_at") or post["updated_at"]) > datetime.now(timezone.utc):
                continue
            try:
                _poll(connection, origin, token, run, post)
            except client.PlatformError as error:
                connection.execute(
                    "UPDATE buyershow_posts SET error=?, next_at=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=?",
                    (str(error)[:200],
                     (datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL * 2)).isoformat(),
                     _now(), run["run_id"], post["product_id"], post["idx"]))
        # ② 补位：把 new 的提交上去（在飞不超过 CONCURRENCY）
        for post in pending:
            if len(in_flight) >= CONCURRENCY:
                break
            item = items.get(post["product_id"])
            if item is None or not item.get("input_oss_key"):
                continue
            try:
                # 先规划场景，再准备文案。待上游文案期间继续处理其他商品。
                if not item.get("scenes"):
                    _plan_scenes(connection, origin, token, run, item)
                    item = items[post["product_id"]] = dict(connection.execute(
                        "SELECT * FROM buyershow_items WHERE run_id=? AND product_id=?",
                        (run["run_id"], post["product_id"])).fetchone())
                if not item.get("copies"):
                    if _plan_copy(connection, origin, token, run, item) is None:
                        continue
                item = items[post["product_id"]] = dict(connection.execute(
                    "SELECT * FROM buyershow_items WHERE run_id=? AND product_id=?",
                    (run["run_id"], post["product_id"])).fetchone())
                if str(run.get("provider") or "platform") == "jimeng":
                    _submit_jimeng(connection, run, item, post)
                    in_flight.append(post)
                    continue
                _submit(connection, origin, token, run, item, post)
                in_flight.append(post)
            except (client.PlatformError, RuntimeError) as error:
                retryable = getattr(error, "retryable", False)
                connection.execute(
                    "UPDATE buyershow_posts SET status=?, error=?, updated_at=? "
                    "WHERE run_id=? AND product_id=? AND idx=?",
                    ("failed" if not retryable else "new", str(error)[:200], _now(),
                     run["run_id"], post["product_id"], post["idx"]))
    return busy


def _finish_run(connection, run):
    rows = connection.execute(
        "SELECT status, publish, product_id FROM buyershow_posts WHERE run_id=?",
        (run["run_id"],)).fetchall()
    if any(row["status"] in ("new", "submitted", "generating") for row in rows):
        return
    generated = sum(1 for row in rows if row["status"] == "generated")
    failed = sum(1 for row in rows if row["status"] in ("failed", "unconfirmed"))
    points = int(connection.execute(
        "SELECT points FROM buyershow_runs WHERE run_id=?", (run["run_id"],)).fetchone()["points"] or 0)
    spent = ("即梦积分（不扣中台点数）" if str(run.get("provider") or "") == "jimeng"
             else f"{points} 点")
    connection.execute(
        "UPDATE buyershow_runs SET status='done', updated_at=? WHERE run_id=?",
        (_now(), run["run_id"]))
    db.log(connection, run["shop_id"], "rpa", "买家秀 · 出图",
           "完成" if not failed else "部分失败",
           detail=f"出图 {generated}/{len(rows)} 篇，失败 {failed} 篇，消耗 {spent}")
    if generated:
        db.alert(connection, "info", "buyershow_review",
                 f"买家秀出图完成：{generated} 篇待审核（消耗 {spent}）",
                 shop_id=run["shop_id"])


def todo(connection, limit=50):
    """待人工处理的篇：图已进图片空间（space_ready）或上传失败（upload_failed）。"""
    ensure_tables(connection)
    origin, _token = _origin_token(connection)
    rows = connection.execute(
        "SELECT p.run_id, p.product_id, p.idx, p.status, p.publish, p.space_keyword,"
        " p.space_state, p.title, p.body, p.topics, p.image_keys, p.error, p.updated_at,"
        " r.shop_id, r.status AS run_status"
        " FROM buyershow_posts p JOIN buyershow_runs r ON r.run_id = p.run_id"
        " WHERE p.publish IN ('space_ready', 'upload_failed')"
        " ORDER BY p.updated_at DESC LIMIT ?", (int(limit),)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        try:
            keys = json.loads(item.get("image_keys") or "[]")
        except json.JSONDecodeError:
            keys = []
        try:
            item["topics"] = json.loads(item.get("topics") or "[]")
        except json.JSONDecodeError:
            item["topics"] = []
        item["image_urls"] = [client.local_image_url(key) for key in keys]
        item["text"] = "\n".join(part for part in [item.get("title") or "",
                                                    item.get("body") or "",
                                                    " ".join(item["topics"])] if part).strip()
        item.pop("image_keys", None)
        out.append(item)
    return {"count": len(out), "posts": out}


def rewrite_copy(connection, run_id, product_id="", idx=None, only_issues=True):
    """按商品标题重写文案（本地规则，面料只用商品标题里的词）。

    product_id + idx：只重写这一篇；只给 product_id：这个商品在本批次的篇；都不给：整批。
    only_issues=True 时只动面料检查不过的篇。已经发出去的篇（光合或搜推已发布）不动，免得记录和线上对不上。
    返回 {"rewritten": n, "skipped": [{product_id, idx, reason}]}。
    """
    from . import copy_guard, copy_writer, scene_planner
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError("批次不存在")
    shop_id = str(dict(run).get("shop_id") or "")
    sql = ("SELECT * FROM buyershow_posts WHERE run_id=? AND status='generated'"
           " AND COALESCE(publish,'')<>'soutui_only'")
    args = [run_id]
    if product_id:
        sql += " AND product_id=?"
        args.append(str(product_id))
        if idx is not None:
            sql += " AND idx=?"
            args.append(int(idx))
    posts = [dict(row) for row in connection.execute(sql + " ORDER BY product_id, idx", args)]
    rewritten, skipped = 0, []
    by_product: dict = {}
    for post in posts:
        by_product.setdefault(post["product_id"], []).append(post)
    stamp = _now()
    for pid, group in by_product.items():
        title = copy_guard.product_title(pid, shop_id, connection, fresh=True)
        if not title:
            for post in group:
                skipped.append({"product_id": pid, "idx": post["idx"],
                                "reason": "商品标题没采到，先去素材中心重新采集这个商品"})
            continue
        item = connection.execute(
            "SELECT scenes, copies FROM buyershow_items WHERE run_id=? AND product_id=?",
            (run_id, pid)).fetchone()
        try:
            scenes = json.loads(item["scenes"] or "[]") if item is not None else []
        except (TypeError, ValueError):
            scenes = []
        # 别的篇是旧稿：把它们用过的标题和句子传进去，只重写坏的那几篇也不会撞句
        keep_titles, keep_lines = [], []
        for post in group:
            try:
                post_topics = json.loads(post.get("topics") or "[]")
            except (TypeError, ValueError):
                post_topics = []
            if copy_guard.problems(title, post.get("title") or "", post.get("body") or "", post_topics):
                continue
            keep_titles.append(post.get("title") or "")
            keep_lines.extend((post.get("body") or "").split("\n"))
        variants = copy_writer.write(scene_planner.profile_from_title(title), scenes,
                                     max(3, len(group)), seed=f"{run_id}|{pid}|rewrite|{stamp}",
                                     avoid_lines=keep_lines, avoid_titles=keep_titles)
        # 候选池里的坏文案也要换掉：重排本篇会按 copies[(idx-1)] 取稿，
        # 只改 posts 不改 copies，一重排假发文案又回来了（1101705636250 就是这么来的）。
        try:
            pool = json.loads(item["copies"] or "[]") if item is not None else []
        except (TypeError, ValueError):
            pool = []
        fixed_pool, pool_changed, spare = [], False, 0
        for entry in pool:
            topics = entry.get("topics") or []
            if not copy_guard.problems(title, entry.get("title") or "", entry.get("body") or "", topics):
                fixed_pool.append(entry)
                continue
            replacement = None
            while spare < len(variants) * 2 and replacement is None:
                candidate = variants[spare % len(variants)]
                spare += 1
                if not copy_guard.problems(title, candidate["title"], candidate["body"],
                                           candidate["topics"]):
                    replacement = dict(entry, title=candidate["title"], body=candidate["body"],
                                       topics=candidate["topics"], source="local",
                                       replaced=entry.get("title") or "")
            pool_changed = True
            fixed_pool.append(replacement or entry)
        if pool_changed:
            connection.execute(
                "UPDATE buyershow_items SET copies=?, updated_at=? WHERE run_id=? AND product_id=?",
                (json.dumps(fixed_pool, ensure_ascii=False), _now(), run_id, pid))
        for post in group:
            if post.get("publish") == "published" or post.get("soutui_status") == "published":
                skipped.append({"product_id": pid, "idx": post["idx"], "reason": "已经发布过，不改"})
                continue
            try:
                topics = json.loads(post.get("topics") or "[]")
            except (TypeError, ValueError):
                topics = []
            if only_issues and not copy_guard.problems(title, post.get("title") or "",
                                                       post.get("body") or "", topics):
                continue
            variant = variants[(int(post["idx"]) - 1) % len(variants)]
            still = copy_guard.problems(title, variant["title"], variant["body"], variant["topics"])
            if still:
                skipped.append({"product_id": pid, "idx": post["idx"], "reason": "重写后仍不过：" + still[0]})
                continue
            connection.execute(
                "UPDATE buyershow_posts SET title=?, body=?, topics=?, updated_at=?"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (variant["title"][:60], variant["body"][:1000],
                 json.dumps(variant["topics"], ensure_ascii=False), _now(), run_id, pid, int(post["idx"])))
            rewritten += 1
    if rewritten:
        db.log(connection, shop_id, "rpa", "买家秀 · 按商品标题重写文案", "完成",
               detail=f"批次 {run_id[-6:]}｜重写 {rewritten} 篇｜跳过 {len(skipped)} 篇")
    return {"rewritten": rewritten, "skipped": skipped}


# ------------------------------------------------------------ 搜推图文：被打回后的自动处理
# 2026-12-15 用户要求：提交 → 发布 → 打回 → 重新生图 串成一个自动任务。
#   · 平台标了劣质 AI 图，去掉后还剩 ≥ 3 张（搜推下限）→ 去掉坏图，用剩下的图重发；
#   · 剩不到 3 张 → 坏几张重出几张（即梦按张补图），出完自动重发，最多 1 轮；
#   · 不是图片的原因失败（没传完 / 抽屉没打开……）、而且没点过「确认」→ 原样重发 1 次；
#     点过确认但没确认成功的不重发（可能已经发出去了，重发会重复），交给人工。
#   · 坑位已满不重试。超过次数或定位不到是哪张图 → 停下，状态写「需人工」。
SOUTUI_MIN_IMAGES = 3
SOUTUI_MAX_IMAGES = 9


def soutui_ai_flags(post):
    if post["soutui_status"] not in ("failed", "selfcheck", "slot_full"):
        return set()
    detail = json.loads(post["soutui_detail"] or "{}")
    return {int(number) for number, label in (detail.get("images") or {}).items()
            if number.isdigit() and re.search(r"劣质\s*AI", str(label), re.I)}


def soutui_image_pending(connection, identity):
    return connection.execute(
        "SELECT 1 FROM rpa_queue WHERE status IN ('queued','claimed') AND action='soutui_image'"
        " AND json_extract(payload,'$.buyershow.run_id')=?"
        " AND json_extract(payload,'$.buyershow.product_id')=?"
        " AND json_extract(payload,'$.buyershow.idx')=? LIMIT 1", identity).fetchone()


def merge_soutui_images(connection, run_id, product_id, sources):
    """在同一商品的批次里另存搜推草稿，引用出图文件并记录原篇图位。"""
    if not isinstance(sources, list) or not 2 <= len(sources) <= SOUTUI_MAX_IMAGES:
        raise ValueError("请选择至少两篇同一商品的原篇")
    selections = {}
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("原篇选图格式不正确")
        idx, picks, revision = (source.get(key) for key in ("idx", "picks", "image_revision"))
        if (type(idx) is not int or idx <= 0 or idx in selections or not isinstance(revision, str)
                or not isinstance(picks, list) or not picks or len(picks) > SOUTUI_MAX_IMAGES
                or any(type(pick) is not int or pick <= 0 for pick in picks)
                or len(set(picks)) != len(picks)):
            raise ValueError("原篇选图格式不正确，请刷新后重选")
        selections[idx] = (sorted(picks), revision)
    count = sum(len(picks) for picks, _ in selections.values())
    if not SOUTUI_MIN_IMAGES <= count <= SOUTUI_MAX_IMAGES:
        raise ValueError(f"合并篇需要 {SOUTUI_MIN_IMAGES}–{SOUTUI_MAX_IMAGES} 张图，当前选了 {count} 张")
    ensure_tables(connection)
    connection.execute("BEGIN IMMEDIATE")
    if not connection.execute("SELECT 1 FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone():
        raise ValueError("批次不存在")
    root = Path(db.DATA).resolve().parent
    image_keys, provenance = [], []
    used_paths = set()
    copy_source = None
    for idx, (picks, revision) in sorted(selections.items()):
        identity = (run_id, product_id, idx)
        post = connection.execute(
            "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
            identity).fetchone()
        if post is None or post["publish"] == "soutui_only":
            raise ValueError(f"第 {idx} 篇不属于此商品的原篇")
        if (post["status"] != "generated" or post["regen_plan"]
                or (post["image_revision"] or "") != revision):
            raise ValueError(f"第 {idx} 篇出图状态已变化，请刷新后重选")
        if post["soutui_status"] == "published" or soutui_image_pending(connection, identity):
            raise ValueError(f"第 {idx} 篇已有搜推发布记录或任务，请选择其他原篇")
        keys = json.loads(post["image_keys"] or "[]")
        flagged = soutui_ai_flags(post)
        for number in picks:
            if number > len(keys):
                raise ValueError(f"第 {idx} 篇第 {number} 张不存在，请刷新后重选")
            if number in flagged:
                raise ValueError(f"第 {idx} 篇第 {number} 张被标为疑似劣质 AI，请取消勾选")
            key = str(keys[number - 1] or "")
            path = (root / key[6:]).resolve()
            if not key.startswith("local:") or not path.is_relative_to(root) or not path.is_file():
                raise ValueError(f"第 {idx} 篇第 {number} 张没有本地原图")
            if path in used_paths:
                raise ValueError(f"第 {idx} 篇第 {number} 张与其他已选图片重复")
            used_paths.add(path)
            image_keys.append(key)
            provenance.append({"idx": idx, "image_number": number})
        if copy_source is None:
            copy_source = post
    keys_json = json.dumps(image_keys, ensure_ascii=False)
    sources_json = json.dumps(provenance)
    existing = connection.execute(
        "SELECT idx FROM buyershow_posts WHERE run_id=? AND product_id=?"
        " AND publish='soutui_only' AND image_keys=? AND soutui_sources=?",
        (run_id, product_id, keys_json, sources_json)).fetchone()
    if existing:
        return {"idx": existing["idx"], "count": count}
    idx = connection.execute(
        "SELECT COALESCE(MAX(idx), 0) + 1 FROM buyershow_posts WHERE run_id=? AND product_id=?",
        (run_id, product_id)).fetchone()[0]
    stamp = _now()
    connection.execute(
        "INSERT INTO buyershow_posts (run_id, product_id, idx, status, image_keys, image_revision,"
        " title, body, topics, publish, soutui_sources, created_at, updated_at)"
        " VALUES (?, ?, ?, 'generated', ?, ?, ?, ?, '[]', 'soutui_only', ?, ?, ?)",
        (run_id, product_id, idx, keys_json, uuid4().hex[:12], copy_source["title"],
         copy_source["body"], sources_json, stamp, stamp))
    return {"idx": idx, "count": count}
AUTO_MAX_DROP = 2       # 去掉坏图重发：最多 2 次（去掉后剩下的图又被标，就转去重出）
# 2026-12-21 运营要求：4 张里有 1 张被标劣质 AI、还剩 3 张能用的，直接去掉坏图用 3 张重发，
# **不要再花积分重新生图**（搜推下限就是 3 张）。所以「还剩 ≥3 张」这种情况不受 AUTO_MAX_DROP 限制：
# 只要好图够 3 张就一直走「去掉坏图」（每掉一张少一张，掉到不足 3 张自然会转去重出，不会死循环）。
AUTO_MAX_REGENDROP = 4
AUTO_MAX_REGEN = 1      # 重新生图：最多 1 轮（只在好图不足 3 张时才重出）
AUTO_MAX_RETRY = 1      # 非图片原因失败的原样重发：最多 1 次


def auto_fix_enabled(connection) -> bool:
    return str(db.get_setting(connection, "soutui_auto_fix", "1") or "1").strip() not in ("0", "false", "off")


def soutui_slot_full(connection, *identity) -> bool:
    """这个商品在搜推是不是「坑位已满」（同批同商品任意一篇标了 slot_full）。

    平台里「坑位已满」是按商品算的：同一商品挂不上就是挂不上。所以判断一个商品的
    自动重发该不该发，要看同批同商品的所有篇，而不只看当前这一篇。
    调用方式：soutui_slot_full(connection, run_id, product_id, idx) 或
              soutui_slot_full(connection, (run_id, product_id, idx))
    """
    parts = identity[0] if len(identity) == 1 and isinstance(identity[0], (tuple, list)) else identity
    run_id = str(parts[0]) if len(parts) > 0 else ""
    product_id = str(parts[1]) if len(parts) > 1 else ""
    if not run_id or not product_id:
        return False
    try:
        row = connection.execute(
            "SELECT 1 FROM buyershow_posts WHERE run_id=? AND product_id=?"
            " AND (soutui_status='slot_full' OR COALESCE(soutui_detail,'') LIKE '%坑位已满%')"
            " LIMIT 1", (run_id, product_id)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None


def _auto_state(row) -> dict:
    try:
        value = json.loads((dict(row).get("auto_fix") or "") or "{}")
    except (TypeError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}


def _auto_save(connection, identity, state, note=""):
    if note:
        state["note"] = note[:160]
        state.setdefault("log", []).append(f"{_now()[5:16]} {note[:120]}")
        state["log"] = state["log"][-8:]
    connection.execute("UPDATE buyershow_posts SET auto_fix=?, updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                       (json.dumps(state, ensure_ascii=False), _now(), *identity))


def _auto_republish(connection, identity, numbers, link_product_id, state, note):
    """用原图号 numbers（1 起）重新排一次搜推图文真提交。"""
    from . import engine
    # 这个商品搜推坑位已满 → 再排一次发布也是白排（平台不让再挂这个商品），不自动重发
    if soutui_slot_full(connection, *identity):
        state["state"] = "manual"
        _auto_save(connection, identity, state,
                   "（坑位已满）不自动重发，等平台腾出坑位后自己点发布")
        return False
    picks = sorted(n - 1 for n in numbers)
    rpa_id, error = engine.enqueue_soutui_image(
        connection, identity[0], identity[1], identity[2], dry_run=False,
        picks=None if picks == [0, 1, 2, 3] else picks, link_product_id=link_product_id)
    if not rpa_id:
        state["state"] = "manual"
        _auto_save(connection, identity, state, f"自动重发没排上：{error or '排队失败'}")
        return False
    state["state"] = "republished"
    state["rpa_id"] = rpa_id
    connection.execute("UPDATE buyershow_posts SET soutui_status='queued' WHERE run_id=? AND product_id=? AND idx=?",
                       identity)
    _auto_save(connection, identity, state, note)
    return True


def soutui_auto_after(connection, payload, result, status):
    """搜推图文真提交的回执处理完之后调用（engine.finish_soutui_video）。返回这次做了什么（空串=没动）。"""
    ref = (payload or {}).get("buyershow") or {}
    if not ref.get("run_id") or not payload.get("confirm") or not auto_fix_enabled(connection):
        return ""
    identity = (str(ref["run_id"]), str(ref.get("product_id") or ""), int(ref.get("idx") or 0))
    row = connection.execute(
        "SELECT p.*, r.provider FROM buyershow_posts p JOIN buyershow_runs r USING(run_id)"
        " WHERE p.run_id=? AND p.product_id=? AND p.idx=?", identity).fetchone()
    if row is None or row["publish"] == "soutui_only":
        return ""
    state = _auto_state(row)
    if status == "published":
        if state:
            state["state"] = "done"
            _auto_save(connection, identity, state, "自动处理后发布成功")
        return "done" if state else ""
    # slot_full（坑位已满）也进来：坑位满 + 被判劣质图时还要「重出坏图」，只是不自动重发（2026-12-18 需求）
    if status not in ("failed", "slot_full"):      # selfcheck 不处理
        return ""
    for key in ("drops", "regens", "retries"):
        state[key] = int(state.get(key) or 0)
    used = sorted({int(n) for n in payload.get("image_numbers") or [] if str(n).isdigit() and 1 <= int(n) <= 4})
    link = str(payload.get("link_product_id") or "")
    link = "" if link == identity[1] else link
    try:
        detail = json.loads(row["soutui_detail"] or "{}")
    except (TypeError, ValueError):
        detail = {}
    bad = sorted({int(n) for n in (detail.get("images") or {}) if str(n).isdigit()})
    facts = (result or {}).get("facts") or {}
    quality = facts.get("quality") or {}
    quality_hit = bool(quality.get("flagged") or quality.get("textHits")) or bool(
        re.search(r"劣质\s*AI", str((result or {}).get("message") or ""), re.I))
    label = lambda numbers: "、".join(str(n) for n in numbers)   # noqa: E731
    # 坑位已满（按商品算）：还能重出坏图，但自动重发没意义（平台不让这个商品再挂素材）
    slot_full = status == "slot_full" or soutui_slot_full(connection, identity)
    if bad and used:
        bad_used = [n for n in bad if n in used]
        good = [n for n in used if n not in bad]
        # 还剩 ≥3 张（搜推下限）就只去掉坏图重发，不重新生图（2026-12-21 运营要求；原先还卡着
        # drops<2，会被拖去重新生图）。只有好图不足 3 张才走下面重出坏图那条路。
        enough = len(good) >= SOUTUI_MIN_IMAGES
        if not slot_full and enough and state["drops"] < AUTO_MAX_REGENDROP:
            state["drops"] += 1
            ok = _auto_republish(connection, identity, good, link, state,
                                 f"第 {label(bad_used)} 张被标劣质 AI，去掉后用剩下 {len(good)} 张重发")
            return "drop" if ok else "manual"
        if str(row["provider"] or "") != "jimeng":
            state["state"] = "manual"
            _auto_save(connection, identity, state, f"第 {label(bad_used)} 张被标劣质 AI，平台通道不支持按张补图，需人工")
            return "manual"
        if state["regens"] >= AUTO_MAX_REGEN:
            state["state"] = "manual"
            _auto_save(connection, identity, state,
                       f"重新生图 {AUTO_MAX_REGEN} 轮后第 {label(bad_used)} 张仍被标劣质 AI，停下等人工")
            return "manual"
        try:
            regenerate_post(connection, identity[0], identity[1], identity[2],
                            replace_indices=[n - 1 for n in bad_used])
        except ValueError as error:
            state["state"] = "manual"
            _auto_save(connection, identity, state, f"自动重新生图没排上：{error}")
            return "manual"
        state["regens"] += 1
        state["state"] = "regen"
        state["numbers"] = used
        state["link"] = link
        state["no_republish"] = bool(slot_full)
        _auto_save(connection, identity, state,
                   (f"第 {label(bad_used)} 张被标劣质 AI，但该商品搜推坑位已满："
                    f"只重出这 {len(bad_used)} 张，不自动重发" if slot_full else
                    f"第 {label(bad_used)} 张被标劣质 AI，剩 {len(good)} 张不够 {SOUTUI_MIN_IMAGES} 张，"
                    f"重出这 {len(bad_used)} 张，出完自动重发"))
        return "regen"
    if quality_hit:
        state["state"] = "manual"
        _auto_save(connection, identity, state, "平台提示劣质 AI，但没定位到是哪几张，需人工挑图")
        return "manual"
    if slot_full:
        # 只是坑位已满（跟劣质图无关）：不自动重发（重发也挂不上），等平台腾坑后人工发
        return ""
    names = " ".join(str(step.get("name") or "") for step in facts.get("steps") or [] if isinstance(step, dict))
    clicked = bool(re.search(r"点「确[认定]」|提交结果|提交-补点", names))
    if clicked:
        state["state"] = "manual"
        _auto_save(connection, identity, state, "点过「确认」但没确认发出去，先到平台看一眼，避免重复发布")
        return "manual"
    if state["retries"] >= AUTO_MAX_RETRY or not used:
        state["state"] = "manual"
        _auto_save(connection, identity, state, f"失败后已自动重发 {state['retries']} 次仍没成功，需人工")
        return "manual"
    state["retries"] += 1
    reason = str(detail.get("reason") or (result or {}).get("message") or "失败")[:60]
    ok = _auto_republish(connection, identity, used, link, state, f"发布失败（{reason}），原样重发一次")
    return "retry" if ok else "manual"


def soutui_auto_tick(connection) -> bool:
    """重新生图出完的篇 → 自动重发搜推。返回是否动过。"""
    if not auto_fix_enabled(connection):
        return False
    ensure_tables(connection)
    rows = connection.execute(
        "SELECT * FROM buyershow_posts WHERE auto_fix LIKE '%\"state\": \"regen\"%' LIMIT 20").fetchall()
    moved = False
    for row in rows:
        identity = (row["run_id"], row["product_id"], int(row["idx"]))
        state = _auto_state(row)
        if state.get("state") != "regen":
            continue
        if row["status"] == "generated" and not row["regen_plan"]:
            if state.get("no_republish") or soutui_slot_full(connection, identity):
                # 坑位已满：坏图重出完了也不自动重发（平台不让这个商品再挂素材），等腾坑后人工发
                state["state"] = "manual"
                state.pop("no_republish", None)
                _auto_save(connection, identity, state,
                           "重新生图完成；该商品搜推坑位已满，未自动重发（腾坑后自己点发布）")
                moved = True
                continue
            _auto_republish(connection, identity, state.get("numbers") or [1, 2, 3, 4], state.get("link") or "",
                            state, "重新生图完成，自动重发搜推")
            moved = True
        elif row["status"] in ("failed", "cancelled", "unconfirmed"):
            state["state"] = "manual"
            _auto_save(connection, identity, state, f"重新生图没成功（{str(row['error'] or row['status'])[:50]}），需人工")
            moved = True
    return moved


# ------------------------------------------------------------ 跨批次找篇
# 2026-12-16：失败的篇散在几十个批次里，只能一批批点进去筛。这里按问题类型跨批次一次捞出来。
FIND_KINDS = {
    "soutui_failed": ("搜推失败", "p.soutui_status='failed'"),
    "quality": ("劣质 AI 图", "p.soutui_detail LIKE '%劣质%' AND COALESCE(p.soutui_status,'')<>'published'"),
    "manual": ("自动处理需人工", "p.auto_fix LIKE '%\"state\": \"manual\"%'"),
    "auto": ("自动处理中", "(p.auto_fix LIKE '%\"state\": \"regen\"%' OR p.auto_fix LIKE '%\"state\": \"republished\"%')"),
    "slot_full": ("坑位已满", "p.soutui_status='slot_full'"),
    "gen_failed": ("出图失败", "p.status IN ('failed','unconfirmed')"),
    "unsent": ("出完图没发", "p.status='generated' AND COALESCE(p.soutui_status,'')='' AND p.publish<>'published'"),
    "copy": ("面料不符", "p.status='generated' AND COALESCE(p.soutui_status,'')<>'published' AND p.publish<>'published'"),
    # 「标记为不再处理（归档）」：只看归档过的篇（其它档默认把归档的藏起来）
    "archived": ("已归档（不再处理）", "COALESCE(p.archived_at,'')<>''"),
}


def archive_posts(connection, rows, archive=True):
    """把选中的篇标记为「不再处理（归档）」/取消归档。

    rows: [{run_id, product_id, idx}]。归档的篇不计入看板「需要人工处理」，
    也不再出现在跨批次找篇的其它分类里（例如 88 篇「坑位已满」归档后横幅就降下来）。
    """
    ensure_tables(connection)
    stamp = _now() if archive else ""
    done, skipped = [], []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        identity = (str(item.get("run_id") or ""), str(item.get("product_id") or ""),
                    int(item.get("idx") or 0))
        if not identity[0] or not identity[1] or identity[2] <= 0:
            continue
        changed = connection.execute(
            "UPDATE buyershow_posts SET archived_at=?, updated_at=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (stamp, _now(), *identity)).rowcount
        (done if changed else skipped).append(identity)
    return {"archived": len(done) if archive else 0, "restored": 0 if archive else len(done),
            "updated": len(done), "skipped": len(skipped)}


def _last_soutui_messages(connection, run_ids):
    """每篇最近一次搜推图文回执的 message（老数据 soutui_detail 是空的，原因只在 rpa_queue 里）。"""
    latest = {}
    for row in connection.execute(
            "SELECT json_extract(payload,'$.buyershow.run_id') AS run_id,"
            " json_extract(payload,'$.buyershow.product_id') AS product_id,"
            " json_extract(payload,'$.buyershow.idx') AS idx,"
            " substr(result, 1, 3000) AS head, updated_at"
            " FROM rpa_queue WHERE action='soutui_image' AND status IN ('failed','done')"
            " AND json_valid(payload) AND json_extract(payload,'$.buyershow.run_id')"
            " IN (SELECT value FROM json_each(?)) ORDER BY updated_at, rowid",
            (json.dumps(sorted(run_ids)),)):
        # result 落库时截到 60000 字，可能不是完整 JSON：只从开头抠 message
        match = re.search(r'"message":\s*"((?:[^"\\]|\\.)*)"', str(row["head"] or ""))
        try:
            message = json.loads(f'"{match.group(1)}"') if match else ""
        except ValueError:
            message = ""
        latest[(str(row["run_id"]), str(row["product_id"]), int(row["idx"] or 0))] = message
    return latest


def find_posts(connection, kind="soutui_failed", query="", days=0, limit=300):
    """跨批次按问题类型找篇。返回 {kinds: [{key,label,count}], rows: [...], total}。"""
    from . import copy_guard
    ensure_tables(connection)
    kind = kind if kind in FIND_KINDS else "soutui_failed"
    where, args = ["COALESCE(p.publish,'')<>'soutui_only'"], []
    query = str(query or "").strip()
    if query:
        where.append("(p.product_id LIKE ? OR p.run_id LIKE ?)")
        args += [f"%{query}%", f"%{query}%"]
    if int(days or 0) > 0:
        where.append("p.updated_at>=?")
        args.append((datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat(timespec="seconds"))
    base = " AND ".join(where) or "1=1"
    # 归档（标记为不再处理）的篇不进各类列表，只在「已归档」那一档里能看到
    active = base + " AND COALESCE(p.archived_at,'')=''"
    template = ("SELECT p.*, r.provider, r.created_at AS run_created, r.shop_id FROM buyershow_posts p"
                " JOIN buyershow_runs r USING(run_id) WHERE {cond} AND ")
    sql = template + active
    sql_all = template + base

    def query_for(key):
        """「已归档」这一档要看全部（含归档），其它档只看没归档的。"""
        return (sql_all if key == "archived" else sql)

    def with_copy(rows):
        out = []
        for row in rows:
            try:
                topics = json.loads(row["topics"] or "[]")
            except (TypeError, ValueError):
                topics = []
            issue = copy_guard.post_issue(connection, row["product_id"], row["shop_id"] or "",
                                          row["title"] or "", row["body"] or "", topics)
            if issue:
                out.append((row, issue))
        return out

    kinds = []
    for key, (label, cond) in FIND_KINDS.items():
        statement = query_for(key)
        if key == "copy":
            count = len(with_copy(connection.execute(statement.format(cond=cond), args).fetchall()))
        else:
            count = connection.execute(
                "SELECT COUNT(*) FROM (" + statement.format(cond=cond) + ")", args).fetchone()[0]
        kinds.append({"key": key, "label": label, "count": int(count)})
    cond = FIND_KINDS[kind][1]
    raw = connection.execute(query_for(kind).format(cond=cond) + " ORDER BY p.updated_at DESC",
                             args).fetchall()
    pairs = with_copy(raw) if kind == "copy" else [(row, "") for row in raw]
    total = len(pairs)
    pairs = pairs[:max(1, min(int(limit or 300), 1000))]
    failed_runs = {row["run_id"] for row, _ in pairs if row["soutui_status"] in ("failed", "slot_full")}
    messages = _last_soutui_messages(connection, failed_runs) if failed_runs else {}
    rows = []
    for row, issue in pairs:
        post = dict(row)
        try:
            detail = json.loads(post.get("soutui_detail") or "{}")
        except (TypeError, ValueError):
            detail = {}
        try:
            keys = json.loads(post.get("image_keys") or "[]")
        except (TypeError, ValueError):
            keys = []
        identity = (post["run_id"], post["product_id"], int(post["idx"]))
        bad = sorted(int(n) for n in (detail.get("images") or {}) if str(n).isdigit())
        reason = (detail.get("reason") or "").strip()
        if not reason and post.get("soutui_status") in ("failed", "slot_full"):
            reason = re.sub(r"^搜推素材(发(视频|图文)出错)?：", "", messages.get(identity, ""))
        if not reason and post.get("status") in ("failed", "unconfirmed"):
            reason = str(post.get("error") or "")
        auto = _auto_state(post)
        rows.append({
            "run_id": post["run_id"], "run_created": post.get("run_created") or "",
            "product_id": post["product_id"], "idx": int(post["idx"]),
            "status": post.get("status"), "publish": post.get("publish"),
            "soutui_status": post.get("soutui_status") or "", "provider": post.get("provider") or "",
            "title": post.get("title") or "", "reason": reason[:160], "bad": bad,
            "images": len(keys), "thumb": client.local_image_url(keys[0]) if keys else "",
            "image_revision": post.get("image_revision") or "", "regen_plan": bool(post.get("regen_plan")),
            "auto_state": auto.get("state") or "", "auto_note": auto.get("note") or "",
            "copy_issue": issue, "updated_at": post.get("updated_at") or "",
        })
    return {"kind": kind, "kinds": kinds, "total": total, "rows": rows}


def mark_published(connection, run_id, product_id, idx, note=""):
    """人审后手动发布完成：记回执，publish → published。"""
    ensure_tables(connection)
    row = connection.execute(
        "SELECT status, space_keyword, publish FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, product_id, idx)).fetchone()
    if row is None:
        raise ValueError("这一篇不存在")
    if row["publish"] == "soutui_only":
        raise ValueError("合并篇的发布状态由搜推回写")
    if row["status"] != "generated":
        raise ValueError(f"这一篇还没出图（status={row['status']}）")
    connection.execute(
        "UPDATE buyershow_posts SET publish='published', space_state=?, error='', updated_at=? "
        "WHERE run_id=? AND product_id=? AND idx=?",
        (str(note or "人工确认已发布")[:200], _now(), run_id, product_id, idx))
    left = connection.execute(
        "SELECT COUNT(*) AS n FROM buyershow_posts WHERE run_id=? AND publish NOT IN "
        "('published','discarded','soutui_only')", (run_id,)).fetchone()["n"]
    if not left:
        connection.execute("UPDATE buyershow_runs SET status='published', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
    db.log(connection, "basichouse_jituan", "rpa", "买家秀 · 标记已发布", "成功",
           detail=f"{run_id} 第{idx}篇 {row['space_keyword'] or ''}")
    return {"ok": True, "run_id": run_id, "product_id": product_id, "idx": idx, "remaining": left}


def image_src(key):
    """回执里的图地址：local: 开头是本机文件（走本地代理），其它走后端代理。"""
    key = str(key or "")
    return client.local_image_url(key)


def run_state(connection, run_id):
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        return None
    origin, _token = _origin_token(connection)
    items = [dict(row) for row in connection.execute(
        "SELECT * FROM buyershow_items WHERE run_id=?", (run_id,))]
    posts = [dict(row) for row in connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx", (run_id,))]
    for item in items:
        for key in ("scenes", "copies", "product_meta"):
            try:
                item[key] = json.loads(item.get(key) or "[]")
            except json.JSONDecodeError:
                item[key] = []
    for post in posts:
        for key in ("image_keys", "topics", "pick", "soutui_sources"):
            try:
                post[key] = json.loads(post.get(key) or "[]")
            except json.JSONDecodeError:
                post[key] = []
        post["image_urls"] = [client.local_image_url(key) for key in (post["image_keys"] or [])]
        post["replace_indices"] = json.loads(post.pop("regen_plan") or "{}").get("slots", [])
        try:
            post["soutui_detail"] = json.loads(post.get("soutui_detail") or "{}")
        except (TypeError, ValueError):
            post["soutui_detail"] = {}
        post["auto_fix"] = _auto_state(post)
        if post["publish"] == "soutui_only" and soutui_image_pending(
                connection, (run_id, post["product_id"], post["idx"])):
            post["soutui_status"] = "queued"
        # 面料检查（发布时也会拦）：列表上先标出来，运营可以一键按商品标题重写
        post["copy_issue"] = ""
        if post.get("status") == "generated" and (post.get("title") or post.get("body")):
            try:
                from . import copy_guard
                post["copy_issue"] = copy_guard.post_issue(
                    connection, post["product_id"], str(dict(run).get("shop_id") or ""),
                    post.get("title") or "", post.get("body") or "", post.get("topics") or [])
            except Exception:  # noqa: BLE001 - 提示坏了不影响列表
                post["copy_issue"] = ""
    merged = sum(1 for post in posts if post["publish"] == "soutui_only")
    total = len(posts) - merged
    generated = sum(1 for post in posts if post["status"] == "generated") - merged
    failed = sum(1 for post in posts if post["status"] in ("failed", "unconfirmed"))
    queued = sum(1 for post in posts if post["status"] == "new")
    running = sum(1 for post in posts if post["status"] in ("submitted", "generating"))
    cancelled = sum(1 for post in posts if post["status"] == "cancelled")
    points = int(dict(run).get("points") or 0)
    spent = ("即梦积分（不扣中台点数）" if str(dict(run).get("provider") or "") == "jimeng"
             else f"实扣 {points} 点")
    return {
        "run": dict(run),
        "items": items,
        "posts": posts,
        "summary": {
            "total": total,
            "merged": merged,
            "generated": generated,
            "failed": failed,
            "queued": queued,
            "running": running,
            "cancelled": cancelled,
            "points": points,
            "line": (f"买家秀 · 出图 {generated}/{total} 篇 · 出图中 {running} 篇"
                     f" · 排队 {queued} 篇 · 失败 {failed} 篇"
                     + (f" · 已取消 {cancelled} 篇" if cancelled else "")
                     + f" · 消耗 {spent}"),
        },
    }


def retry_missing(connection, run_id, picks_products=None, *, idx=None):
    """把「没有主图」拦下来的篇救回来：重新取主图 → 传 OSS → 篇回到 new，pipeline 会重新排。

    先跑一次采集（`engine.enqueue_collect_materials`）再调它，就形成「采集 → 重试」的闭环。
    """
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError("批次不存在")
    run = dict(run)
    origin, token = _origin_token(connection)
    if not token:
        raise ValueError("还没有平台 token：先在买家秀页点「读平台 token」")
    wanted = set(str(item) for item in (picks_products or []))
    items = [dict(row) for row in connection.execute(
        "SELECT * FROM buyershow_items WHERE run_id=?", (run_id,))]
    retried, missing, failed = [], [], []
    retried_posts = 0
    for item in items:
        product_id = str(item["product_id"])
        if wanted and product_id not in wanted:
            continue
        # 只处理「还有失败篇」的商品；同一商品已经生好的篇不动
        broken = connection.execute(
            "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=?"
            " AND status='failed' AND (? IS NULL OR idx=?)", (run_id, product_id, idx, idx)).fetchall()
        if not broken:
            continue
        key = str(item.get("input_oss_key") or "")
        try:
            # 即梦提交时会重新挑参考图。已有的 OSS key 不能说明这次预检会通过。
            if not key or (run["provider"] == "jimeng" and not item.get("image_provided")):
                source = resolve_main_image(product_id, run.get("shop_id") or "", reject_unusable=True)
                if not key and not source:
                    missing.append(product_id)
                    continue
            if not key:
                try:
                    key = client.upload_image(origin, token, source)
                except (client.PlatformError, OSError, ValueError) as error:
                    # 2026-12-24：上传主图时 urlopen 抛 URLError（WinError 10061 连接被拒），
                    # 原来这里只接 PlatformError → 异常一路穿出 tick → 「买家秀流水线异常」，
                    # 整条流水线每一轮都炸在同一张图上，生图全停。单张图失败只记这一条，
                    # 不影响其它商品；这一条下一个 tick 还会自动重试。
                    failed.append({"product_id": product_id,
                                   "error": f"上传主图失败：{type(error).__name__} {str(error)[:100]}",
                                   "source": str(source)[:200]})
                    LOGGER.warning("重排缺图篇：上传主图失败 %s｜%s｜%s",
                                   product_id, type(error).__name__, str(source)[:160])
                    continue
                connection.execute(
                    "UPDATE buyershow_items SET input_oss_key=?, error='', updated_at=?"
                    " WHERE run_id=? AND product_id=?", (key, _now(), run_id, product_id))
        except client.PlatformError as error:
            failed.append({"product_id": product_id, "error": str(error)[:120]})
            continue
        count = 0
        for post in broken:
            identity = (run_id, product_id, post["idx"])
            plan = post["regen_plan"]
            if plan:
                replacement = json.loads(plan)
                detail = json.loads(post["soutui_detail"] or "{}")
                reasons = [detail.get("reason") or "", *(detail.get("images") or {}).values()]
                if not replacement.get("scene") and any(re.search(r"劣质\s*AI", reason, re.I) for reason in reasons):
                    replacement["scene"] = _plan_replacement_scene(
                        connection, dict(run, run_created_at=run["created_at"]), identity,
                        replacement["id"], post["image_prompt"])
                    plan = json.dumps(replacement, ensure_ascii=False)
            auto = _auto_state(post)
            if auto.get("state") == "manual":
                auto.pop("state")
                auto.pop("note", None)
            count += connection.execute(
                "UPDATE buyershow_posts SET status='new', error='', next_at=NULL, updated_at=?,"
                " regen_plan=?, auto_fix=? WHERE run_id=? AND product_id=? AND idx=? AND status='failed'",
                (_now(), plan, json.dumps(auto, ensure_ascii=False) if auto else "", *identity)).rowcount
        if count:
            retried.append(product_id)
            retried_posts += count
    if retried:
        connection.execute("UPDATE buyershow_runs SET status='running', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
    _retry_locked(lambda: db.log(
        connection, run.get("shop_id") or "", "rpa", "买家秀 · 重试缺图篇",
        "已重排" if retried else "没有可重排的篇",
        detail=f"恢复 {len(retried)} 个商品｜仍缺主图 {len(missing)} 个｜失败 {len(failed)} 个"))
    return {"retried": retried, "retried_posts": retried_posts, "missing": missing, "failed": failed}


def resume_run(connection, run_id):
    """「暂停」之后接着跑：把人工终止取消掉的篇放回 new，批次回到 running。

    只恢复**已经有主图**的商品（items.input_oss_key 非空）；没有素材的篇留着 cancelled，
    免得又把一轮失败刷出来。
    """
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError("批次不存在")
    origin, token = _origin_token(connection)
    if not token:
        raise ValueError("还没有平台 token：先在买家秀页点「读平台 token」")
    ready = [row["product_id"] for row in connection.execute(
        "SELECT product_id FROM buyershow_items WHERE run_id=? AND COALESCE(input_oss_key,'')!=''",
        (run_id,))]
    restored = 0
    for product_id in ready:
        restored += connection.execute(
            "UPDATE buyershow_posts SET status='new', error='', next_at=NULL, updated_at=?"
            " WHERE run_id=? AND product_id=? AND status='cancelled'",
            (_now(), run_id, product_id)).rowcount
    left = connection.execute(
        "SELECT COUNT(*) AS n FROM buyershow_posts WHERE run_id=? AND status='cancelled'",
        (run_id,)).fetchone()["n"]
    if restored:
        connection.execute("UPDATE buyershow_runs SET status='running', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
    _retry_locked(lambda: db.log(
        connection, run["shop_id"] or "", "local", "买家秀 · 恢复批次",
        "已恢复" if restored else "没有可恢复的篇",
        detail=f"{run_id}：放回队列 {restored} 篇｜仍取消 {left} 篇（缺主图）"))
    return {"run_id": run_id, "restored": restored, "left": left}


def stop_run(connection, run_id):
    """人工终止一批：没出图的篇直接取消，队列里属于本批的采集任务一起撤掉。

    注意「叫不回来」的部分：已经提交给平台的在飞篇（`submitted`/`generating`）钱已经付了，
    平台不会退点，它们会在下一轮 `_poll` 落成 generated/failed；
    但批次转 `cancelled` 之后 `tick` 不再推进它，也不会再往平台上提交新的篇。
    """
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError("批次不存在")
    before = {row["status"]: row["n"] for row in connection.execute(
        "SELECT status, COUNT(*) AS n FROM buyershow_posts WHERE run_id=? GROUP BY 1", (run_id,))}
    active = connection.execute(
        "UPDATE buyershow_posts SET status='cancelled', error='人工终止', updated_at=?"
        " WHERE run_id=? AND status IN ('new','submitted','generating')",
        (_now(), run_id)).rowcount
    connection.execute("UPDATE buyershow_runs SET status='cancelled', updated_at=? WHERE run_id=?",
                       (_now(), run_id))
    # 撤掉还在排队、属于本批的采集任务（已经采完的不动，图留着还能复用到别的批次）
    dropped = 0
    for row in connection.execute(
            "SELECT rpa_id, payload FROM rpa_queue WHERE action='collect_product'"
            " AND status='queued'").fetchall():
        try:
            queued = json.loads(row["payload"] or "{}")
        except ValueError:
            continue
        if str(queued.get("run_id") or "") != run_id:
            continue
        dropped += connection.execute(
            "UPDATE rpa_queue SET status='cancelled', result=?, updated_at=?"
            " WHERE rpa_id=? AND status='queued'",
            (json.dumps({"cancelled": "批次已终止，不再采集"}, ensure_ascii=False),
             _now(), row["rpa_id"])).rowcount
    _retry_locked(lambda: db.log(
        connection, run["shop_id"] or "", "local", "买家秀 · 终止批次", "已终止",
        detail=f"{run_id}：取消 {active} 篇｜撤销排队采集 {dropped} 个｜"
               f"终止前 生成中 {before.get('generating', 0)} 已提交 {before.get('submitted', 0)}"))
    return {"run_id": run_id, "cancelled_posts": active, "cancelled_jobs": dropped,
            "inflight": int(before.get("generating", 0)) + int(before.get("submitted", 0))}


def review(connection, run_id, action, selected=None, picks=None):
    """审核：publish=按勾选派生新批次发布；discard=这批不发（图与点数保留）。"""
    ensure_tables(connection)
    run = connection.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError("批次不存在")
    if action == "discard":
        connection.execute("UPDATE buyershow_runs SET status='discarded', updated_at=? WHERE run_id=?",
                           (_now(), run_id))
        # 注意：不要在这里塞 ok=True —— api 层是 jsonify(ok=True, **result),
        # 会撞成「got multiple values for keyword argument 'ok'」直接 500
        return {"action": "discard"}
    if action != "publish":
        raise ValueError("action 只能是 publish 或 discard")
    wanted = set(selected or [])
    for key, value in (picks or {}).items():
        wanted.add(key)
    rows = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY product_id, idx", (run_id,)).fetchall()
    chosen = [dict(row) for row in rows if f"{row['product_id']}:{row['idx']}" in wanted]
    if any(row["publish"] == "soutui_only" for row in chosen):
        raise ValueError("合并篇请使用独立的搜推发布入口")
    if not chosen:
        raise ValueError("没有勾选任何一篇")
    origin, _token = _origin_token(connection)
    short = str(run_id).replace("bs-", "")[-6:]
    queued = []
    skipped = []
    for row in chosen:
        if row["regen_plan"]:
            raise ValueError(f"第 {row['idx']} 篇补图未完成，暂不能上传")
        # 幂等：正在传/已经传好（space_ready）/已发布的篇不再重复下单
        if str(row.get("publish") or "") in ("uploading", "uploaded", "space_ready", "published"):
            skipped.append({"product_id": row["product_id"], "idx": row["idx"],
                            "publish": row["publish"]})
            continue
        pick = (picks or {}).get(f"{row['product_id']}:{row['idx']}")
        images = json.loads(row.get("image_keys") or "[]")
        if pick is not None:
            if len(set(pick)) < 3:
                raise ValueError("每篇至少保留 3 张图")
            images = [images[int(value)] for value in sorted({int(value) for value in pick})
                      if 0 <= int(value) < len(images)]
        if len(images) != 4:
            raise ValueError(f"第 {row['idx']} 篇按勾选剩 {len(images)} 张，发布要 4 张")
        # 关键词必须**带上商品**：同一批次里两个商品都有「第 1 篇」，
        # 只用 run 尾号 + 篇号会撞成同一个关键词，图片空间回查就分不清是谁的图
        keyword = f"种草{short}-{str(row['product_id'])[-4:]}p{row['idx']}"
        if row.get("image_revision"):
            keyword = f"种草{row['image_revision']}"
        urls = [_publish_url(origin, key) for key in images]
        names = [f"{keyword}-{index}.jpg" for index in range(1, len(images) + 1)]
        from . import engine as engine_module
        rpa_id = engine_module.enqueue_buyershow_space_upload(
            connection, run["shop_id"], keyword, urls, names)
        connection.execute(
            "UPDATE buyershow_posts SET pick=?, publish='uploading', space_keyword=?,"
            " space_rpa=?, space_state='queued', updated_at=? "
            "WHERE run_id=? AND product_id=? AND idx=?",
            (json.dumps(sorted({int(value) for value in (pick or [0, 1, 2, 3])})), keyword,
             rpa_id, _now(), run_id, row["product_id"], row["idx"]))
        queued.append({"product_id": row["product_id"], "idx": row["idx"],
                       "keyword": keyword, "rpa_id": rpa_id})
    connection.execute("UPDATE buyershow_runs SET status='reviewed', updated_at=? WHERE run_id=? AND status<>'running'",
                       (_now(), run_id))
    return {"action": "publish", "queued": len(queued), "uploads": queued, "skipped": skipped}
