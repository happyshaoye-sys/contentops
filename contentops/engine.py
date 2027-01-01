"""共享能力层执行引擎：素材降级链 → 变体生成 → 查重预检 → 双通道发布。"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import workflow as flow

from . import buyershow, channels, const, copy_guard, db, dedupe, flywheel, media, opportunity_auto, rules, specs, submissions, variants, video_flywheel

LOGGER = logging.getLogger("contentops.engine")
WAKE = threading.Event()
ENGINE_LOCK = threading.Lock()
RPA_HEARTBEAT = {"at": 0.0, "client": "", "version": ""}
MAX_TASK_IMAGES = 4
MAIN_VIDEO_REVIEW_DELAYS = (3, 5, 10, 20, 30, 45)
# 主图视频「等千牛审核」是否自动定时重试。
# 关掉的理由（2026-12-12 用户确认）：每轮重试都会让执行端自动开标签页去查审核，
# 浏览器会持续自己加载；而且没审过的素材本来就勾不动，自动跑意义不大。
# 关掉后上传完若没过审就停在「待挂载」，过审后由人工点一次发布（2 小时内不会重传）。
MAIN_VIDEO_AUTO_REVIEW_RETRY = False
# 「视频发布」通道包含的动作；其余动作都归「生图」通道。
# 两条通道可以并行，同一条通道内串行（同一商品的视频同时改会互相冲掉）。
# 「视频发布」各坑位通道：不同坑位可以并行（2026-12-12），但同一商品必须互斥
# （同一商品的两个坑位同时开页会互相干扰，主图视频位的 save 是全量覆盖）。
# 2026-12-23 用户拍板：**发布类动作一律串行** —— 搜推图文（soutui_image）也并进这条通道。
# 原因：两条通道真并行时，两边都会 chrome.windows.update(focused)+tabs.update(active)+
# Page.bringToFront 抢前台，被挤到后台的那个页面会被 Chrome 冻结，而两边都靠 CDP
# 坐标点击（Input.dispatchMouseEvent）→ 点空、卡步；另外 closeStaleEditorTabs()
# 会把 creator.guanghe|huodong 的标签页直接关掉。历史上（全量 975 条完成记录）
# 两条通道同分钟撞车 0 次，串行不会掉产能。
LANE_ACTIONS = {
    "main": ("attach_basic_video", "reference_material", "itemvideo_sync"),
    "soutui": ("soutui_video", "soutui_image"),
    "guanghe": ("content_publish",),
}
VIDEO_LANE_ACTIONS = tuple(action for group in LANE_ACTIONS.values() for action in group)


# ------------------------------------------------------------------ 基础工具
def transition(connection, task, status, *, note="", reason="", channel="", detail=""):
    """状态机受控流转，并写任务事件与执行日志。"""
    current = task["status"]
    if status == current:
        connection.execute("UPDATE tasks SET notes=?, updated_at=? WHERE id=?", (note or task["notes"], db.now(), task["id"]))
        return True
    allowed = const.TRANSITIONS.get(current, set())
    if status not in allowed:
        LOGGER.warning("拒绝流转 %s → %s（任务 %s）", current, status, task["id"])
        return False
    connection.execute(
        "UPDATE tasks SET status=?, notes=?, terminal_reason=?, updated_at=? WHERE id=?",
        (status, note or "", reason, db.now(), task["id"]),
    )
    connection.execute(
        "INSERT INTO task_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (uuid4().hex, task["id"], current, status, channel, reason, (detail or note)[:2000], db.now()),
    )
    if status in ("failed", "circuit_open", "needs_attention"):
        db.alert(connection, "warning", f"task_{status}",
                 f"任务 {task['product_id']}（{task['style_code']}）进入{const.STATUS_LABEL[status]}：{note or reason}",
                 shop_id=task["shop_id"], task_id=task["id"])
    return True


def reload_task(connection, task_id):
    row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    return dict(row) if row else None


def output_dir(task_id, asset_id):
    return db.DATA / "output" / task_id / asset_id


def record_asset(connection, task, *, asset_type, source_level, reference, sha256, path, version, size=0):
    asset_id = uuid4().hex
    connection.execute(
        """INSERT INTO assets (asset_id, task_id, shop_id, product_id, style_code, asset_type,
        source_level, reference, sha256, path, version, bytes, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (asset_id, task["id"], task["shop_id"], task["product_id"], task["style_code"], asset_type,
         source_level, reference[:1000], sha256, str(path), version, size, db.now()),
    )
    return asset_id


# ------------------------------------------------------------------ 素材降级链
def _materials_dir(product_id, shop_id):
    return flow.material_directory(product_id, shop_id)


def resolve_materials(connection, task):
    """4.3 素材获取降级链：L1 增强接口 → L2 基础接口 → L3 页面采集 → L4 人工补充。"""
    shop_id, product_id = task["shop_id"], task["product_id"]
    record = flow.catalog().get(product_id, {})
    excluded_photo = record.get("excluded_photo", "")
    seen = {record["excluded_digest"]} if "excluded_digest" in record else set()
    credentials = flow.shop_credentials(shop_id)
    read_state = channels.state(connection, shop_id, "official_read")
    online, level, notes = {}, "", []
    browser_title = ""

    if all(credentials) and read_state["state"] != "OPEN":
        try:
            online = flow.lookup_taobao(product_id, basic=True, credentials=credentials)
            pro = os.getenv("CONTENT_ITEM_PRO", "") == "1"
            level = "L1" if pro else "L2"
            channels.close_channel(connection, shop_id, "official_read", "授权商品读取正常")
            db.log(connection, shop_id, "official_read", "读取商品", "成功", task_id=task["id"],
                   detail=f"{level} 接口返回 {len(online.get('images') or [])} 个主图地址")
        except flow.WorkflowError as error:
            notes.append(f"官方接口未通过：{error}")
            db.log(connection, shop_id, "official_read", "读取商品", "失败", task_id=task["id"],
                   error_type="readback_failed", detail=str(error))
            if all(credentials) and read_state["state"] == "CLOSED":
                channels.open_channel(connection, shop_id, "official_read", "官方商品读取失败，等待复核授权")

    main_sources = [(url, "商品主图") for url in (online.get("images") or [])[:10] if url]
    detail_sources = [(url, "商品详情图") for url in (online.get("detail_images") or [])[:15] if url]
    evidence_main, evidence_detail = [], []
    mains = details = []
    if main_sources or detail_sources:
        mains, _ = flow.collect_images(main_sources, MAX_TASK_IMAGES, seen, excluded_photo, evidence_main)
        details, _ = flow.collect_images(detail_sources, 4, seen.copy(), excluded_photo, evidence_detail)

    if not mains:
        browser = flow.load_browser_materials(product_id, shop_id)
        if browser:
            # 商品标题是文案生成和商品关联匹配的关键，采集到就一路带着用
            browser_title = str(browser.get("title") or "").strip()
            sources = [(str(path), "商品主图") for path in browser.get("images", [])]
            detail_sources_browser = [(str(path), "商品详情图") for path in browser.get("detail_images", [])]
            evidence_main, evidence_detail = [], []
            mains, _ = flow.collect_images(sources, MAX_TASK_IMAGES, seen, excluded_photo, evidence_main)
            details, _ = flow.collect_images(detail_sources_browser, 4, seen.copy(), excluded_photo, evidence_detail)
            for asset in evidence_main + evidence_detail:
                asset["reference"] = browser.get("browser_references", {}).get(asset["reference"], asset["reference"])
            level = "L3"
            notes.append(f"使用浏览器扩展采集的 {len(mains)} 张主图")
            db.log(connection, shop_id, "rpa", "读取商品素材", "成功", task_id=task["id"], detail="L3 页面采集")

    if not mains:
        directory = _materials_dir(product_id, shop_id)
        evidence_main, evidence_detail = [], []
        mains, _ = flow.collect_images(
            flow.local_photos(directory / "主图", "商品主图") or flow.local_photos(directory, "商品主图"),
            MAX_TASK_IMAGES, seen, excluded_photo, evidence_main)
        details, _ = flow.collect_images(
            flow.local_photos(directory / "详情图", "商品详情图"), 4, seen.copy(), excluded_photo, evidence_detail)
        if mains:
            level = "L4"
            notes.append("使用本机素材目录补充")
            db.log(connection, shop_id, "local", "读取商品素材", "成功", task_id=task["id"], detail="L4 人工补充")

    if not mains:
        return None, {"error": "该商品没有可用主图素材，已进入人工补充队列。" + ("；".join(notes) if notes else ""),
                      "level": "L4"}

    level = level or "L4"
    version = uuid4().hex
    archive = db.DATA / "materials" / shop_id
    archive.mkdir(parents=True, exist_ok=True)
    stored = []
    for asset in evidence_main + evidence_detail:
        payload = asset.pop("payload", b"")
        path = archive / asset["sha256"]
        if not path.is_file() and payload:
            pending = path.with_suffix(".tmp")
            pending.write_bytes(payload)
            pending.replace(path)
        record_asset(connection, task, asset_type=asset["asset_type"], source_level=asset["source_level"] if level == "L4" else level,
                     reference=asset["reference"], sha256=asset["sha256"], path=path, version=version,
                     size=path.stat().st_size if path.is_file() else 0)
        stored.append(asset)
    title = (online.get("title") or browser_title
             or flow.catalog().get(product_id, {}).get("title") or task["title"] or f"商品 {product_id}")
    return {
        "level": level,
        "mains": mains,
        "details": details,
        "sources": stored,
        "title": title.splitlines()[0][:160],
        "version": version,
        "note": "；".join(notes),
    }, None


# ------------------------------------------------------------------ 生成
def variant_index(connection, task):
    """变体轨道按主键序列取号：同商品同位置的第 N 条成片用第 N 条轨道，避免同质化。"""
    prior = connection.execute(
        """SELECT COUNT(*) FROM generations g JOIN tasks t ON t.id=g.task_id
        WHERE t.shop_id=? AND t.product_id=? AND t.style_code=? AND t.position_type=?""",
        (task["shop_id"], task["product_id"], task["style_code"], task["position_type"])).fetchone()[0]
    return int(prior) + int(task["retry_count"] or 0)


def maybe_queue_publish(connection, task):
    """设置里打开「自动发布」且该内容位置有执行端通路时，直接排入发布队列。

    频控不通过时不排队（任务留在待发布，由人工决定），避免自动把商品刷到上限。
    """
    if not int(db.get_setting(connection, "auto_publish", 0) or 0):
        return False
    allowed = str(db.get_setting(connection, "autopublish_positions", "main,guangguang") or "")
    allowed_positions = {item.strip() for item in allowed.split(",") if item.strip()}
    target = const.POSITION_TARGET.get(task["position_type"], {})
    if not target.get("auto") or task["position_type"] not in allowed_positions:
        return False
    ok, reason = channels.publish_guard(connection, task)
    if not ok:
        db.log(connection, task["shop_id"], "local", "自动发布跳过", "阻断", task_id=task["id"],
               error_type="quota_blocked", detail=reason)
        return False
    connection.execute("UPDATE tasks SET publish_requested=1, channel_pref=?, updated_at=? WHERE id=?",
                       (target.get("channel") or "", db.now(), task["id"]))
    db.log(connection, task["shop_id"], "local", "自动排队发布", "排队", task_id=task["id"],
           detail=f"{const.POSITION_LABEL.get(task['position_type'], '')} → {target.get('label', '')}")
    return True


def _model_cost(connection, generator, seconds, detail=""):
    if generator == "template":
        unit = 0.0
    elif generator == "jimeng":
        unit = float(db.get_setting(connection, "cost_jimeng", 3.5))
    else:
        unit = float(db.get_setting(connection, "cost_seedance", 4.0))
    scale = max(1.0, seconds / 12.0)
    return round(unit * scale, 2)


def _budget_left(connection):
    budget = float(db.get_setting(connection, "daily_budget", 300.0))
    spent = connection.execute("SELECT COALESCE(SUM(cost),0) FROM generations WHERE started_at>=?",
                               (_day_start_iso(),)).fetchone()[0]
    return budget - float(spent)


def _day_start_iso():
    local = datetime.now(timezone.utc) + timedelta(hours=8)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return (start - timedelta(hours=8)).isoformat(timespec="seconds")


def _try_auto_collect(connection, task, error):
    """素材缺失时派一次浏览器采集。返回 True 表示已派单、等着回执，不必再判失败。"""
    if str((error or {}).get("level") or "") != "L4":
        return False
    try:
        config = json.loads(task["variant_config"] or "{}")
    except (TypeError, ValueError):
        config = {}
    if int(config.get("collect_tries") or 0) >= 1:
        return False
    info = rpa_info()
    if not info.get("online"):
        return False
    config["collect_tries"] = int(config.get("collect_tries") or 0) + 1
    connection.execute("UPDATE tasks SET variant_config=?, updated_at=? WHERE id=?",
                       (json.dumps(config, ensure_ascii=False), db.now(), task["id"]))
    enqueue_collect_product(connection, task["id"])
    transition(connection, task, "needs_attention",
               note="官方通道不可用，已派浏览器采集素材；采到后会自动重新排队。",
               reason="collecting")
    return True


def produce(connection, task):
    """执行一个生产任务：素材 → 变体 → 生成 → 查重 → 待检查。"""
    if not transition(connection, task, "fetching", note="正在按降级链获取商品素材"):
        return
    task = reload_task(connection, task["id"])
    materials, error = resolve_materials(connection, task)
    if error:
        # 官方通道没授权、本地也没有缓存时，先自动派一次浏览器采集，
        # 采到就重新排队；否则任务只能一直卡在「素材缺失」。
        if _try_auto_collect(connection, task, error):
            return
        connection.execute("UPDATE tasks SET retry_count=retry_count+1 WHERE id=?", (task["id"],))
        task = reload_task(connection, task["id"])
        limit = int(db.get_setting(connection, "max_retry", 2))
        if task["retry_count"] >= limit:
            transition(connection, task, "failed", note=error["error"], reason="materials_missing")
        else:
            transition(connection, task, "needs_attention", note=error["error"] + " 补图后可重新排队。",
                       reason="materials_missing")
        return

    connection.execute(
        "UPDATE tasks SET title=?, source=?, image_count=?, updated_at=? WHERE id=?",
        (materials["title"], f"{materials['level']} · 主图 {len(materials['mains'])} 张 · 详情图 {len(materials['details'])} 张",
         len(materials["mains"]) + len(materials["details"]), db.now(), task["id"]),
    )
    task = reload_task(connection, task["id"])
    if not transition(connection, task, "generating", note=f"按{materials['level']}素材生成，变体轨道 #{task['retry_count']}"):
        return
    task = reload_task(connection, task["id"])

    if task["generator"] == "jimeng":
        from . import jimengflow

        jimengflow.prepare(connection, task, materials)
        return
    generate_local(connection, task, materials)


def generate_local(connection, task, materials):
    spec = specs.get(connection, task["position_type"])
    if spec is None:
        transition(connection, task, "failed", note="目标位置缺少规格定义", reason="spec_mismatch")
        return
    plan_spec = specs.plan(connection, task["position_type"], ratio=task["ratio"] or None,
                           duration=task["duration_target"] or None)
    generator = task["generator"] if task["generator"] in ("template", "seedance") else "template"
    cost = _model_cost(connection, generator, plan_spec["duration"])
    if cost > 0 and _budget_left(connection) < cost:
        transition(connection, task, "needs_attention", note="单日模型成本已达预算上限，生成暂停", reason="budget")
        db.alert(connection, "warning", "budget_exceeded", "单日模型成本达到预算上限，生成队列已暂停",
                 shop_id=task["shop_id"])
        return

    index = variant_index(connection, task)
    config = variants.allocate(index, task["position_type"], salt=f"{task['product_id']}|{task['style_code']}")
    config["framing_note"] = "按变体取景裁剪"
    generation_id = uuid4().hex
    started = db.now()
    connection.execute(
        """INSERT INTO generations (generation_id, task_id, model_channel, variant_config, position_type,
        spec_applied, cost, status, retry_count, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)""",
        (generation_id, task["id"], generator, json.dumps(config, ensure_ascii=False), task["position_type"],
         json.dumps(plan_spec, ensure_ascii=False), cost, index, started),
    )
    connection.commit()

    work = output_dir(task["id"], generation_id)
    frames = variants.frame_plan(config, materials["mains"], materials["details"], plan_spec["duration"])
    began = time.monotonic()
    try:
        if generator == "seedance":
            result = _generate_seedance(connection, task, work, frames, plan_spec)
        else:
            result = media.render(work, frames, width=plan_spec["width"], height=plan_spec["height"],
                                  fps=int(db.get_setting(connection, "render_fps", 24)),
                                  audio_code=(config.get("audio") or {}).get("code", "silent"),
                                  seconds=plan_spec["duration"])
    except (media.MediaError, flow.WorkflowError, OSError, ValueError) as error:
        LOGGER.warning("生成失败 %s: %s", task["id"], error)
        connection.execute("UPDATE generations SET status='failed', error_type='render', detail=?, finished_at=? WHERE generation_id=?",
                           (str(error)[:500], db.now(), generation_id))
        task = reload_task(connection, task["id"])
        limit = int(db.get_setting(connection, "max_retry", 2))
        if int(task["retry_count"] or 0) < limit:
            connection.execute("UPDATE tasks SET retry_count=retry_count+1 WHERE id=?", (task["id"],))
            task = reload_task(connection, task["id"])
            transition(connection, task, "failed", note=f"生成失败，已记录重试：{error}", reason="generation_failed")
            connection.execute("UPDATE tasks SET status='pending', updated_at=? WHERE id=?", (db.now(), task["id"]))
        else:
            transition(connection, task, "failed", note=f"生成连续失败：{error}", reason="generation_failed")
        db.log(connection, task["shop_id"], "local", "生成成片", "失败", task_id=task["id"],
               error_type="render", detail=str(error)[:400])
        return

    duration = float(result["meta"]["duration"])
    width, height = result["meta"]["width"], result["meta"]["height"]
    asset_id = record_asset(connection, task, asset_type="成片", source_level="生成", reference=str(result["video"]),
                            sha256=media.digest(result["video"]), path=result["video"], version=generation_id,
                            size=result["meta"]["bytes"])
    connection.execute(
        "UPDATE generations SET status='succeeded', output_asset_id=?, cost=?, duration_ms=?, finished_at=?, detail=? WHERE generation_id=?",
        (asset_id, cost, int((time.monotonic() - began) * 1000), db.now(),
         json.dumps({"audio": result["audio"], "frames": len(frames)}, ensure_ascii=False), generation_id),
    )
    db.log(connection, task["shop_id"], "local", "生成成片", "成功", task_id=task["id"],
           detail=f"{width}×{height} {duration:.1f} 秒 · {variants.describe(config)}")

    # 4.5 查重预检
    outcome, score, detail = dedupe.precheck(
        connection, task=task, asset_id=asset_id, video_path=result["video"],
        caption=task["caption"] or variants.caption_for(task["module"], materials["title"], task["position_type"], config),
        settings=db.all_settings(connection),
    )
    db.log(connection, task["shop_id"], "local", "查重预检", "通过" if outcome == "pass" else ("预警" if outcome == "warn" else "拦截"),
           task_id=task["id"], detail=f"重复率 {score:.0%}")
    if outcome == "block":
        limit = int(db.get_setting(connection, "max_retry", 2))
        if int(task["retry_count"] or 0) < limit:
            connection.execute("UPDATE tasks SET retry_count=retry_count+1 WHERE id=?", (task["id"],))
            connection.execute("UPDATE tasks SET status='pending', updated_at=?, notes=? WHERE id=?",
                               (db.now(), f"查重拦截（重复率 {score:.0%}），换变体轨道重试", task["id"]))
        else:
            transition(connection, task, "failed", note=f"查重连续拦截，重复率 {score:.0%}；建议更换素材或变体策略",
                       reason="dedupe_blocked")
        return

    caption = task["caption"] or variants.caption_for(task["module"], materials["title"], task["position_type"], config)
    tags = json.loads(task["tags"] or "[]") or variants.tags_for(task["module"], materials["title"], task["position_type"], config)
    caption, tags, linked, problems = rules.apply(connection, task, caption, tags, title=materials["title"])
    if problems:
        db.log(connection, task["shop_id"], "local", "模块硬约束校验", "阻断", task_id=task["id"],
               error_type="spec_mismatch", detail="；".join(problems)[:400])
        transition(connection, task, "failed", note="模块硬约束未通过：" + "；".join(problems), reason="spec_mismatch")
        return
    ai_label = 1 if generator in ("jimeng", "seedance") else 0
    connection.execute(
        """UPDATE tasks SET caption=?, tags=?, product_ids=?, variant_config=?, variant_id=?, ratio=?, duration_target=?,
        asset=?, ai_label=?, updated_at=? WHERE id=?""",
        (caption, json.dumps(tags, ensure_ascii=False), json.dumps(linked), json.dumps(config, ensure_ascii=False),
         f"{task['position_type']}-{index}", plan_spec["ratio"], int(duration), generation_id, ai_label,
         db.now(), task["id"]),
    )
    media.make_package(reload_task(connection, task["id"]), work, {**result["meta"], "audio": result["audio"]})
    task = reload_task(connection, task["id"])
    auto = int(db.get_setting(connection, "auto_approve", 1))
    if auto:
        transition(connection, task, "review", note=f"预检通过（重复率 {score:.0%}），自动放行至待发布", channel="local")
        task = reload_task(connection, task["id"])
        transition(connection, task, "ready", note="可提交发布", channel="local")
        maybe_queue_publish(connection, reload_task(connection, task["id"]))
    else:
        transition(connection, task, "review", note=f"预检通过（重复率 {score:.0%}），等待人工抽检", channel="local")


def _generate_seedance(connection, task, work, frames, plan_spec):
    """火山方舟图生视频：单帧参考图，按位置规格缩放。"""
    from PIL import Image

    work.mkdir(parents=True, exist_ok=True)
    frame_path = work / "seedance-frame.jpg"
    media.prepare_frame(frames[0][0], frame_path, plan_spec["width"], plan_spec["height"])
    video = work / "raw.mp4"
    flow.ark_video(frame_path, video, task["remote_id"], lambda remote: connection.execute(
        "UPDATE tasks SET remote_id=?, updated_at=? WHERE id=?", (remote, db.now(), task["id"])))
    target = work / "video.mp4"
    media.run("-i", video, "-t", str(plan_spec["duration"]),
              "-vf", f"scale={plan_spec['width']}:{plan_spec['height']}:force_original_aspect_ratio=decrease,"
                     f"pad={plan_spec['width']}:{plan_spec['height']}:(ow-iw)/2:(oh-ih)/2,setsar=1",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-movflags", "+faststart", target)
    video.unlink(missing_ok=True)
    frame_path.unlink(missing_ok=True)
    media.prepare_frame(frames[0][0], work / "cover.jpg", plan_spec["width"], plan_spec["height"], "contain")
    return {"video": target, "cover": work / "cover.jpg", "meta": media.probe(target), "audio": "source"}


# ------------------------------------------------------------------ 发布
def request_publish(connection, task, *, exec_channel="", caption=None):
    """提交发布：频控校验 → 通道选择 → 协议层或 RPA。"""
    if task["status"] != "ready":
        return False, "任务不在待发布状态"
    ok, message = channels.publish_guard(connection, task)
    if not ok:
        transition(connection, task, "failed", note=message, reason="quota_blocked")
        return False, message
    if not task["asset"]:
        return False, "缺少成片，无法发布"
    channel, reason = channels.pick_channel(connection, task)
    if exec_channel in ("protocol", "rpa"):
        allowed, why = channels.available(connection, task["shop_id"], exec_channel)
        if not allowed:
            return False, f"{const.CHANNEL_LABEL[exec_channel]}不可用：{why}"
        channel = exec_channel
    if not channel:
        transition(connection, task, "needs_attention", note=f"没有可用执行通道：{reason}", reason="no_channel")
        return False, f"没有可用执行通道：{reason}"

    if caption:
        connection.execute("UPDATE tasks SET caption=?, updated_at=? WHERE id=?", (caption[:300], db.now(), task["id"]))
        task = reload_task(connection, task["id"])
    attempt = connection.execute("SELECT COUNT(*) FROM publishes WHERE task_id=?", (task["id"],)).fetchone()[0] + 1
    publish_id = uuid4().hex
    connection.execute(
        """INSERT INTO publishes (publish_id, task_id, shop_id, asset_id, publish_channel, position_type, exec_channel,
        status, attempt, ai_label, caption, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'publishing', ?, ?, ?, ?, ?)""",
        (publish_id, task["id"], task["shop_id"], task["asset"], task["publish_channel"] or "guanghe",
         task["position_type"], channel, attempt, task["ai_label"], task["caption"], message, db.now()),
    )
    connection.execute("UPDATE tasks SET publish_requested=1, channel_pref=?, updated_at=? WHERE id=?",
                       (channel, db.now(), task["id"]))
    task = reload_task(connection, task["id"])
    transition(connection, task, "publishing", note=f"{const.CHANNEL_LABEL[channel]}执行发布 · {message}", channel=channel)
    task = reload_task(connection, task["id"])
    if channel == "rpa":
        return dispatch_rpa(connection, task, publish_id)
    return dispatch_protocol(connection, task, publish_id)


def dispatch_rpa(connection, task, publish_id):
    """把上传/提交动作放进 RPA 队列，由集团店浏览器里的扩展执行。"""
    work = output_dir(task["id"], task["asset"])
    payload = {
        "task_id": task["id"],
        "publish_id": publish_id,
        "shop_id": task["shop_id"],
        "platform_shop_id": task["shop_id"],
        "product_id": task["product_id"],
        "style_code": task["style_code"],
        "module": task["module"],
        "position_type": task["position_type"],
        "channel": task["publish_channel"],
        "caption": task["caption"],
        "tags": json.loads(task["tags"] or "[]"),
        "ai_label": bool(task["ai_label"]),
        "linked_products": json.loads(task["product_ids"] or "[]") or [task["product_id"]],
        "video_url": f"/api/tasks/{task['id']}/video.mp4",
        "cover_url": f"/api/tasks/{task['id']}/cover.jpg",
        "package_url": f"/api/tasks/{task['id']}/package.zip",
        "duration": task["duration_target"],
        "ratio": task["ratio"],
        "workdir": str(work),
        # 千牛素材中心的「上传文件」要走本地文件，直连路径给扩展
        "video_path": str(work / "video.mp4"),
        "cover_path": str(work / "cover.jpg"),
    }
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, ?, ?, 'publish_submit', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, task["id"], task["shop_id"], json.dumps(payload, ensure_ascii=False), db.now(), db.now()),
    )
    db.log(connection, task["shop_id"], "rpa", "发布提交", "排队", task_id=task["id"],
           detail="等待浏览器扩展领取任务")
    if not rpa_online():
        db.alert(connection, "warning", "rpa_offline", "RPA 通道没有在线扩展，发布任务将等待浏览器接入",
                 shop_id=task["shop_id"], task_id=task["id"])
    return True, f"已进入 RPA 队列（{const.POSITION_LABEL.get(task['position_type'], '')}）"


def dispatch_protocol(connection, task, publish_id):
    """协议层发布：调用已配置的发布服务；未配置时转人工并标注。"""
    service = flow.publisher(task["publish_channel"] or "guanghe")
    if not service:
        connection.execute("UPDATE publishes SET status='failed', error_type='no_service', detail=? WHERE publish_id=?",
                           ("发布服务未配置", publish_id))
        transition(connection, reload_task(connection, task["id"]), "needs_attention",
                   note="协议层发布服务未配置，可改走 RPA 或配置发布服务", reason="no_service")
        return False, "协议层发布服务未配置"
    work = output_dir(task["id"], task["asset"])
    package = work / "package.zip"
    if not package.is_file():
        media.make_package(task, work, {"width": 0, "height": 0, "duration": 0, "audio": "silent"})
    job = dict(task)
    job["channel"] = task["publish_channel"] or "guanghe"
    try:
        status, receipt = flow.submit_package(job, package, service)
    except flow.SubmissionUnknown as error:
        connection.execute("UPDATE publishes SET status='unknown', detail=? WHERE publish_id=?", (str(error), publish_id))
        transition(connection, reload_task(connection, task["id"]), "unknown",
                   note=str(error), reason="readback_failed")
        return True, str(error)
    except (flow.WorkflowError, OSError) as error:
        connection.execute("UPDATE publishes SET status='failed', detail=? WHERE publish_id=?", (str(error), publish_id))
        return _publish_failure(connection, task, "protocol", str(error), publish_id)
    connection.execute("UPDATE publishes SET status=?, receipt=?, published_at=? WHERE publish_id=?",
                       (status, receipt, db.now(), publish_id))
    task = reload_task(connection, task["id"])
    if status == "published":
        connection.execute("UPDATE tasks SET status='published', receipt=?, published_at=?, updated_at=? WHERE id=?",
                           (receipt, db.now(), db.now(), task["id"]))
        db.log(connection, task["shop_id"], "protocol", "发布提交", "已发布", task_id=task["id"], detail=receipt)
    else:
        connection.execute("UPDATE tasks SET status='submitted', receipt=?, published_at=?, updated_at=? WHERE id=?",
                           (receipt, db.now(), db.now(), task["id"]))
        db.log(connection, task["shop_id"], "protocol", "发布提交", "已提交", task_id=task["id"], detail=receipt)
    return True, f"协议层已提交，回执 {receipt}"


def _publish_failure(connection, task, channel, message, publish_id="", error_type=""):
    """发布失败：允许一次单向切换，切换后再失败即终态。"""
    if publish_id:
        connection.execute("UPDATE publishes SET status='failed', error_type=?, detail=? WHERE publish_id=?",
                           (error_type or "failed", message[:500], publish_id))
    db.log(connection, task["shop_id"], channel, "发布提交", "失败", task_id=task["id"],
           error_type=error_type or "failed", detail=message[:400])
    allow, why = channels.can_switch(connection, task)
    if error_type in ("captcha", "login_expired", "signature_rejected"):
        channels.open_channel(connection, task["shop_id"], channel, message[:200])
    if not allow:
        transition(connection, reload_task(connection, task["id"]), "needs_attention",
                   note=f"{message}（{why}）", reason="switch_exhausted")
        return False, message
    other = "protocol" if channel == "rpa" else "rpa"
    ok, reason = channels.available(connection, task["shop_id"], other)
    if not ok:
        transition(connection, reload_task(connection, task["id"]), "needs_attention",
                   note=f"{message}；备用通道不可用：{reason}", reason="switch_exhausted")
        return False, message
    channels.record_switch(connection, task, channel, other, message[:200])
    task = reload_task(connection, task["id"])
    connection.execute("UPDATE tasks SET status='ready', channel_pref=?, updated_at=? WHERE id=?",
                       (other, db.now(), task["id"]))
    task = reload_task(connection, task["id"])
    db.alert(connection, "warning", "channel_switched",
             f"任务 {task['product_id']} 发布从{const.CHANNEL_LABEL[channel]}切换到{const.CHANNEL_LABEL[other]}",
             shop_id=task["shop_id"], task_id=task["id"])
    return True, f"{message} → 已切换到{const.CHANNEL_LABEL[other]}重试一次"


# ------------------------------------------------------------------ RPA 队列
def rpa_heartbeat(client="extension", version=""):
    RPA_HEARTBEAT["at"] = time.time()
    RPA_HEARTBEAT["client"] = client
    if version:
        RPA_HEARTBEAT["version"] = version


def rpa_online():
    timeout = 120
    return (time.time() - RPA_HEARTBEAT["at"]) < timeout


def rpa_info():
    """执行端连接信息：在线状态、客户端、版本，以及版本是否满足最低要求。"""
    online = rpa_online()
    version = RPA_HEARTBEAT.get("version") or ""
    def _parts(value):
        return [int(item) for item in re.findall(r"\d+", value or "")][:3]
    current, minimum = _parts(version), _parts(const.EXTENSION_MIN_VERSION)
    outdated = bool(online and current and minimum and current < minimum)
    return {
        "online": online,
        "client": RPA_HEARTBEAT.get("client") or "",
        "version": version,
        "min_version": const.EXTENSION_MIN_VERSION,
        "outdated": outdated,
        "age_seconds": int(time.time() - RPA_HEARTBEAT["at"]) if RPA_HEARTBEAT["at"] else None,
        "reason": ("执行端版本过旧，请到 chrome://extensions 重新加载扩展"
                   if outdated else "" if online else "执行端未连接"),
    }


def claim_rpa(connection, client="extension", shop_id=None, lane=None, exclude_products=(),
              exact_images=False, trend_binding=False, trend_precise=False):
    rpa_heartbeat(client)
    # 被中断的任务不要马上重新派：执行端可能还卡在里面，重复派只会反复卡死。
    stale = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(timespec="seconds")
    stamp = db.now()
    connection.execute(
        "UPDATE rpa_queue SET status='queued', claimed_by='', claimed_at=NULL, updated_at=? "
        "WHERE status='claimed' AND claimed_at<?", (stamp, stale))
    # 业务分道（2026-12-12）：
    #   lane=image  生图类（其余动作都算）
    #   lane=video  所有视频发布动作（兼容旧的单通道调用）
    #   lane=main / soutui / guanghe  按坑位细分，互不阻塞
    # exclude_products：同一商品在别的通道正在跑时先不派，避免两个坑位同时开同一商品页。
    lane_sql = ""
    lane_args = []
    if lane in LANE_ACTIONS:
        actions = LANE_ACTIONS[lane]
        lane_sql = f" AND action IN ({','.join('?' * len(actions))})"
        lane_args = list(actions)
    elif lane == "video":
        lane_sql = f" AND action IN ({','.join('?' * len(VIDEO_LANE_ACTIONS))})"
        lane_args = list(VIDEO_LANE_ACTIONS)
    elif lane == "image":
        lane_sql = f" AND action NOT IN ({','.join('?' * len(VIDEO_LANE_ACTIONS))})"
        lane_args = list(VIDEO_LANE_ACTIONS)
    excl_sql = ""
    excl_args = []
    products = [str(item) for item in (exclude_products or []) if str(item).strip()][:20]
    if products:
        excl_sql = (" AND COALESCE(json_extract(payload, '$.product_id'), '') NOT IN ("
                    + ",".join("?" * len(products)) + ")")
        excl_args = products
    capability_sql = "" if exact_images else " AND NOT COALESCE(json_extract(payload,'$.require_exact_images'),0)"
    # 心跳版本属于最后一个连接的浏览器。分派时还要检查实际领单端。
    if not trend_binding:
        capability_sql += (" AND action NOT IN ('opportunity_api_submit','opportunity_submit',"
                           "'opportunity_api_discover','opportunity_discover','opportunity_analyze')")
    # 2026-12-28：领单端还要带 trend_precise=1（3.78.74 起：提报回执逐条按 ID 复核、分页读 100、
    # 带 daily_max 额度校验）。旧扩展只会用旧协议 → 不让它领商机类任务。
    if not trend_precise:
        capability_sql += (" AND action NOT IN ('opportunity_api_submit','opportunity_submit',"
                           "'opportunity_api_discover','opportunity_discover','opportunity_analyze')")
    row = connection.execute(
        # 任务的默认店铺是 local（中台没指定店铺时），任何执行端都能领，否则这些任务会一直排队
        "SELECT * FROM rpa_queue WHERE (status='queued' OR (status='waiting_review'"
        " AND action='attach_basic_video' AND json_extract(payload, '$.next_review_at')<=?))"
        " AND (? IS NULL OR shop_id=? OR shop_id=? OR shop_id='')"
        + lane_sql + excl_sql + capability_sql +
        " ORDER BY created_at LIMIT 1",
        (stamp, shop_id, shop_id, const.DEFAULT_SHOP, *lane_args, *excl_args)).fetchone()
    if row is None:
        return None
    claimed = connection.execute(
        "UPDATE rpa_queue SET status='claimed', claimed_by=?, claimed_at=?, updated_at=? WHERE rpa_id=? AND status=?",
        (client, stamp, stamp, row["rpa_id"], row["status"])).rowcount
    if claimed != 1:
        return None
    item = dict(row)
    item["payload"] = json.loads(item["payload"])
    return item


def _trim_result(result, limit=40):
    """把要落库的执行结果压小，但**保持 JSON 合法**（直接切片会把 JSON 切坏，事后无法解析）。"""
    if not isinstance(result, dict):
        return result
    trimmed = dict(result)
    facts = trimmed.get("facts")
    if isinstance(facts, dict):
        facts = dict(facts)
        items = facts.get("items")
        if isinstance(items, list):
            # 每个商机的商品明细也要收窄，否则 5 个商机 × 50 件就把 JSON 撑爆
            facts["items"] = [
                ({**item, "panel_items": (item.get("panel_items") or [])[:8]}
                 if isinstance(item, dict) else item)
                for item in items[:limit]
            ]
            if len(items) > limit:
                facts["items_truncated"] = len(items) - limit
        for key in ("targets", "scanned", "results", "calls", "apis"):
            rows = facts.get(key)
            if isinstance(rows, list) and len(rows) > limit:
                facts[key] = rows[:limit]
                facts[f"{key}_truncated"] = len(rows) - limit
        trimmed["facts"] = facts
    message = trimmed.get("message")
    if isinstance(message, str) and len(message) > 1500:
        trimmed["message"] = message[:1500] + "…"
    return trimmed


def enqueue_discover(connection, shop_id, module, keywords="", sort_by="", pages=2, read_products=True, max_cards=12):
    """让扩展读取提报类模块的清单（趋势卡片 / 可报名新品）。"""
    action = "opportunity_discover" if module == "opportunity" else "newproduct_discover"
    rpa_id = uuid4().hex
    payload = {"module": module, "shop_id": shop_id}
    if module == "opportunity":
        payload["keywords"] = keywords or ""
        payload["sort_by"] = sort_by or "需求热度"
        payload["pages"] = max(1, min(10, int(pages or 2)))
        payload["read_products"] = bool(read_products)
        payload["max_cards"] = max(1, min(30, int(max_cards or 12)))
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, ?, ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, action, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    detail = ""
    if module == "opportunity":
        detail = f"排序 {payload['sort_by']} · 前 {payload['pages']} 页"
        if payload["keywords"]:
            detail += f" · 关键词「{payload['keywords']}」"
        detail += " · 顺带读面板商品" if payload["read_products"] else " · 只读卡片"
    db.log(connection, shop_id, "rpa", f"读取清单 · {const.MODULE_LABEL.get(module, module)}", "排队",
           detail=detail)
    return rpa_id


def enqueue_analyze(connection, shop_id, module, keys, max_pages=3, *, batch_id):
    """只读复查当前批次指定商机的商品。"""
    rpa_id = uuid4().hex
    payload = {"module": module, "shop_id": shop_id, "targets": keys[:40], "batch_id": batch_id,
               "max_pages": max(1, min(10, int(max_pages or 3)))}
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_analyze', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", f"匹配候选 · {const.MODULE_LABEL.get(module, module)}", "排队",
           detail=f"{len(payload['targets'])} 个商机，最多翻 {payload['max_pages']} 页找卡片")
    return rpa_id


def enqueue_api_explore(connection, shop_id, calls, timeout=12):
    """通用接口探索：把 {api, data} 矩阵交给扩展在页面主世界逐个调用（用于摸清参数）。"""
    payload = {"module": "opportunity", "shop_id": shop_id,
               "calls": calls[:40], "timeout": int(timeout) * 1000}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_explore', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "接口探索 · 商机发现", "排队", detail=f"试 {len(calls)} 个接口调用")
    return rpa_id


def finish_api_explore(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=50), ensure_ascii=False)[:30000],
                        db.now(), row["rpa_id"]))
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "接口探索 · 商机发现",
           "成功" if state != "failed" else "失败", detail=message[:400])
    return True, f"接口探索完成：{message}"


DEFAULT_GUANGHE_TOPIC = "秋冬时髦新穿搭"


def guanghe_topic(connection) -> str:
    """光合发布默认挂的话题活动（发图文/发视频都带）。设置成空就跳过选话题。"""
    value = db.get_setting(connection, "guanghe_topic", DEFAULT_GUANGHE_TOPIC)
    return str(value if value is not None else DEFAULT_GUANGHE_TOPIC).strip()[:40]


def copy_block(connection, shop_id, product_id, title="", body="", topics=()):
    """发布前的面料检查（2026-12-15）：返回拦截原因，空串 = 放行。

    文案里出现商品标题没有的面料词、或商品是「仿××」而文案漏了「仿」→ 拦下不发。
    只拦真发布；「只填不发」的自检不拦。检查本身出错时放行并记日志（不能因为检查坏了全线停发）。
    """
    try:
        reason = copy_guard.check_post(connection, product_id, shop_id, title, body, topics)
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("面料检查出错，放行：%s", exc)
        return ""
    if reason:
        db.log(connection, shop_id or "", "rpa", "文案面料检查", "已拦下",
               detail=f"商品 {product_id}｜{reason}"[:300])
    return reason


def _post_copy_block(connection, post, shop_id="", *, include_topics=True):
    topics = []
    if include_topics:
        try:
            topics = json.loads(post["topics"] or "[]")
        except (TypeError, ValueError):
            pass
    return copy_block(connection, shop_id, str(post["product_id"]), str(post["title"] or ""),
                      str(post["body"] or ""), topics)


def _run_shop(connection, run_id):
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    return str(dict(run)["shop_id"]) if run is not None else ""


def enqueue_content_publish(connection, task_id, do_submit=False, declaration="含AI生成内容",
                            form="image", image_path=""):
    """内容中心发布：让扩展填充光合发布页（图片/正文/话题/商品/创作者声明）。
    do_submit=False 时只填充并回读校验（自检），不点发布。"""
    task = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task is None:
        return None, "任务不存在"
    if task["module"] != "content":
        return None, "只有内容中心任务走光合发布"
    try:
        tags = json.loads(task["tags"] or "[]")
    except (TypeError, ValueError):
        tags = []
    if do_submit:
        blocked = copy_block(connection, task["shop_id"], task["product_id"], task["title"] or "",
                             task["caption"] or "", tags)
        if blocked:
            return None, blocked
    payload = {
        "module": "content",
        "shop_id": task["shop_id"],
        "task_id": task_id,
        "product_id": task["product_id"],
        "do_submit": bool(do_submit),
        "declaration": declaration,
        "form": "video" if form == "video" else "image",
        "topic": guanghe_topic(connection),
        "cover_url": f"/media/{task_id}/cover.jpg",
        "task": {"caption": task["caption"] or "", "tags": tags,
                 "product_id": task["product_id"], "title": task["title"] or ""},
    }
    # 图文传本地图片、视频传本地视频：执行端和服务器在同一台机器，直接把绝对路径给它
    asset_dir = db.DATA / "output" / task_id / (task["asset"] or "")
    local_image = str(image_path or "")
    if not local_image:
        cover = asset_dir / "cover.jpg"
        if cover.is_file():
            local_image = str(cover)
    if local_image:
        payload["image_path"] = local_image
    video = asset_dir / "video.mp4"
    if video.is_file():
        payload["video_path"] = str(video)
        cover = asset_dir / "cover.jpg"
        payload["cover_path"] = str(cover) if cover.is_file() else ""
    # 主图视频（千牛素材中心）走两段式：进素材库 → 挂商品视频位，成片名唯一化便于选片
    if str(task["publish_channel"] or "") == "basic" and video.is_file():
        chain_id, _target, unique_name = enqueue_basic_video_chain(
            connection, task["shop_id"], task["product_id"], str(video), task_id=task_id)
        return chain_id, f"已排队主图视频两段式（{unique_name}）：进素材库 → 挂商品视频位"
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, ?, ?, 'content_publish', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, task_id, task["shop_id"], json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, task["shop_id"], "rpa",
           "光合发布" if do_submit else "光合自检填充",
           "排队", task_id=task_id,
           detail=f"正文 {len(payload['task']['caption'])} 字 · 话题 {len(tags)} 个 · 商品 {task['product_id']}")
    return rpa_id, ""


def enqueue_content_batch(connection, task_ids, do_submit=False, form="image"):
    """批量把多条内容任务排进光合发布队列（执行端按顺序领取，一条一条做）。
    返回 (已排队 rpa_id 列表, 跳过的 [{task_id, reason}])。"""
    queued = []
    skipped = []
    for task_id in list(task_ids or [])[:50]:
        task_id = str(task_id or "").strip()
        if not task_id:
            continue
        rpa_id, error = enqueue_content_publish(connection, task_id, do_submit, form=form)
        if rpa_id:
            queued.append(rpa_id)
        else:
            skipped.append({"task_id": task_id, "reason": error or "排队失败"})
    return queued, skipped


def enqueue_probe_links(connection, shop_id, url, click_text="", click_point=None, dump_rows=False,
                        dump_text="", click_find=None, hover_text="", then_click_text=""):
    """页面结构探针：导出链接/菜单/上传控件，用来定位千牛这类 SPA 的真实入口。

    click_find：按「表格列」定位并点击，形如
    {"header": "视频", "head_also": "卖点介绍", "row_index": 0, "inner": "i,svg,img"}。
    hover_text：只悬停不点击（一级菜单要 hover 才展开二级面板）。
    then_click_text：悬停展开后再点面板里的那一项（div/span 也认）。
    """
    payload = {"module": "content", "shop_id": shop_id, "url": url}
    if hover_text:
        payload["hover_text"] = str(hover_text)[:20]
    if then_click_text:
        payload["then_click_text"] = str(then_click_text)[:20]
    if click_text:
        payload["click_text"] = str(click_text)[:20]
    if isinstance(click_point, dict) and click_point.get("x") is not None:
        payload["click_point"] = {"x": int(click_point.get("x") or 0), "y": int(click_point.get("y") or 0)}
    if dump_rows:
        payload["dump_rows"] = True
    if dump_text:
        payload["dump_text"] = str(dump_text)[:20]
    if click_find:
        spec = dict(click_find) if isinstance(click_find, dict) else {"header": str(click_find)[:20]}
        spec["header"] = str(spec.get("header") or "")[:20]
        spec["row_index"] = int(spec.get("row_index") or 0)
        spec["inner"] = str(spec.get("inner") or "i,svg,img")[:40]
        if spec.get("head_also"):
            spec["head_also"] = str(spec["head_also"])[:20]
        payload["click_find"] = spec
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'probe_links', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "页面结构探针", "排队", detail=url[:160])
    return rpa_id


def enqueue_collect_materials(connection, product_id, shop_id="", run_id=""):
    """派扩展去商品页采集主图/详情图（不依赖 tasks 行）。

    买家秀批次常常是被「没有主图」拦下来的：这里给它一个按商品 ID 直接采集的入口，
    采完 `data/browser-materials/<shop>/<product>` 就有图，重试时就能拿到主图。
    """
    product_id = str(product_id or "").strip()
    if not product_id.isdigit():
        return None, "商品 ID 不合法"
    shop = str(shop_id or const.DEFAULT_SHOP)
    payload = {"module": "content", "product_id": product_id, "shop_id": shop,
               "run_id": str(run_id or "")}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'collect_product', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop, "rpa", "采集商品素材 · 内容源", "排队",
           detail=f"商品 {product_id}" + (f"｜批次 {run_id}" if run_id else ""))
    return rpa_id, None


def enqueue_style_code_fetch(connection, product_id, shop_id="", run_id=""):
    """派扩展取一次「款号/商家编码」，用来给归档目录补前缀。

    共享盘目录规范是 `<款号>-<商品ID>`；款号只在 `style_mappings` 里，
    而这个映射以前只有走 h5api 采集成功时才会写。归档时发现没有款号就派一条，
    采完下次归档（或 artifacts 补归档）就能用上，不会一直挂着裸商品 ID。
    同商品 10 分钟内不重复派，避免每出一篇就派一条。
    """
    product_id = str(product_id or "").strip()
    if not product_id.isdigit():
        return None
    shop = str(shop_id or const.DEFAULT_SHOP)
    since = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    exists = connection.execute(
        "SELECT 1 FROM rpa_queue WHERE action='style_code_fetch' AND created_at>=?"
        " AND payload LIKE ? LIMIT 1", (since, f'%"{product_id}"%')).fetchone()
    if exists is not None:
        return None
    payload = {"module": "content", "shop_id": shop, "product_id": product_id,
               "run_id": str(run_id or "")}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'style_code_fetch', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop, "rpa", "补款号 · 归档前缀", "排队",
           detail=f"商品 {product_id}" + (f"｜批次 {run_id}" if run_id else ""))
    return rpa_id


def enqueue_collect_product(connection, task_id):
    """派扩展打开商品页采集素材（主图/详情图/标题），采到后自动重新排队。
    没有它，任务在官方通道不可用时只能一直停在「素材缺失」。"""
    task = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task is None:
        return None
    payload = {"module": "content", "task_id": task_id, "product_id": task["product_id"],
               "shop_id": task["shop_id"]}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, ?, ?, 'collect_product', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, task_id, task["shop_id"], json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, task["shop_id"], "rpa", "采集商品素材 · 内容源", "排队", task_id=task_id,
           detail=f"商品 {task['product_id']}")
    return rpa_id


def enqueue_basic_video_chain(connection, shop_id, product_id, video_path, task_id=""):
    """主图视频两段式：①成片传进千牛素材库（channel=basic 上传）②回素材中心挂到商品视频位。

    成片先复制成唯一文件名（商品ID-短随机.mp4），第二段就是按这个名字在「视频选择」弹层里勾选，
    不然素材库里一堆 video.mp4 根本分不清是哪条。
    """
    source = Path(str(video_path))
    if not source.is_file():
        raise FileNotFoundError(f"成片不存在：{source}")
    folder = Path(db.DATA) / "output" / "_attach"
    folder.mkdir(parents=True, exist_ok=True)
    unique_name = f"{product_id}-{uuid4().hex[:8]}{source.suffix or '.mp4'}"
    target = folder / unique_name
    shutil.copy2(source, target)
    payload = {"module": "content", "shop_id": shop_id, "channel": "basic",
               "product_id": str(product_id), "video_path": str(target), "do_submit": True,
               "form": "video", "task_id": task_id,
               "chain_attach": {"product_id": str(product_id), "video_path": str(target),
                                "video_name": unique_name}}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, ?, ?, 'publish_submit', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, task_id or "", shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "主图视频 · 第一段（进素材库）", "排队", task_id=task_id or None,
           detail=f"商品 {product_id}｜{unique_name}")
    return rpa_id, str(target), unique_name


def enqueue_attach_basic_video(connection, shop_id, product_id, video_path, task_id="", video_name="",
                               skip_upload=False, search_key="", pick_any=False, force=False,
                               inspect_only=False, resume_uploaded=False, upload_title="", upload_covers=(),
                               upload_card_key="", manual_capture=False, protocol_direct=False):
    """主图视频 · 第二段：素材中心「视频」格 → 视频上传 → 在弹层里勾选成片 → 确认上传。

    这条弹层（视频选择）就是商品位的选片口，比「先传我的素材库再采纳」少一大圈。
    video_name：弹层里要勾选的那张卡片的名字（默认取成片文件名）。
    """
    payload = {"module": "content", "shop_id": shop_id, "product_id": str(product_id),
               "video_path": str(video_path)}
    if video_name:
        payload["video_name"] = str(video_name)[:60]
    if skip_upload or resume_uploaded:
        payload["skip_upload"] = True
    if resume_uploaded:
        payload["resume_uploaded"] = True
        if upload_title:
            payload["upload_title"] = str(upload_title)[:80]
        if upload_covers:
            payload["upload_covers"] = [str(cover)[:400] for cover in upload_covers[:4]]
        if upload_card_key:
            payload["upload_card_key"] = str(upload_card_key)[:400]
    if search_key:
        payload["search_key"] = str(search_key)[:60]
    if pick_any:
        payload["pick_any"] = True
    if force:
        payload["force"] = True
    if inspect_only:
        payload["inspect_only"] = True
    if manual_capture:
        payload["manual_capture"] = True
    if protocol_direct:
        payload["protocol_direct"] = True
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, ?, ?, 'attach_basic_video', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, task_id or "", shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "主图视频直传 · 素材中心", "排队", task_id=task_id or None,
           detail=f"商品 {product_id}")
    return rpa_id


def enqueue_buyershow_page_diag(connection, shop_id, url, seconds=20):
    """买家秀：诊断某个页面加载（抓失败请求）。"""
    payload = {"module": "content", "shop_id": shop_id, "url": str(url), "seconds": int(seconds)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_page_diag', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 页面诊断", "排队", detail=str(url)[:160])
    return rpa_id


def finish_buyershow_page_diag(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:60000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 页面诊断",
           "成功" if state != "failed" else "失败",
           detail=str((result or {}).get("message") or "")[:300])
    return state != "failed", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_publish(connection, shop_id, product_id, keyword, title, body,
                             topics=(), count=4, dry_run=False):
    """买家秀：种草发布页填表（dry_run 只填不发）。面料检查不过返回 None。"""
    if not dry_run and copy_block(connection, shop_id, product_id, title, body, topics):
        return None
    payload = {"module": "content", "shop_id": shop_id, "product_id": str(product_id),
               "keyword": str(keyword), "title": str(title)[:30], "body": str(body)[:1000],
               "topics": [str(value) for value in (topics or [])][:10],
               "count": int(count), "dry_run": bool(dry_run)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 种草发布", "排队",
           detail=f"商品 {product_id}｜关键词 {keyword}{'（只填不发）' if dry_run else ''}")
    return rpa_id


def finish_buyershow_publish(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 种草发布",
           {"ok": "已发布", "needs_review": "待确认"}.get(state, "失败"),
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_space_upload(connection, shop_id, keyword, urls, names):
    """买家秀：让执行端把 4 张图传进图片空间（文件名 种草<尾号>-N.jpg）。"""
    payload = {"module": "content", "shop_id": shop_id, "keyword": str(keyword),
               "urls": [str(value) for value in urls], "names": [str(value) for value in names]}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_space_upload', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 图片空间上传", "排队",
           detail=f"{len(payload['urls'])} 张｜关键词 {keyword}")
    return rpa_id


def soutui_upload_keyword(run_id, product_id, idx, revision=""):
    """本地上传用的唯一文件名前缀（图片空间按文件名搜图时，靠它把刚传的几张认回来）。"""
    if revision:
        return f"搜推{revision}"
    tail = re.sub(r"[^0-9a-zA-Z]", "", str(run_id or "").split("-")[-1])[:6] or "run"
    pid = re.sub(r"[^0-9]", "", str(product_id or ""))[-4:] or "0000"
    return f"搜推{tail}{pid}p{int(idx)}"


# 图片空间（光合/搜推共用的 sucai-selector-ng 素材库）的体积硬约束，
# 摘自 2026-12-04 的 RPA 回执弹层原文：
#   「图片要求：最小宽度720；文件大小不低于200KB；文件大小不超过20MB」
# 低于 200KB 的图在选图器里会直接显示「文件大小不符合要求」且不可勾选 ——
# 尺寸达标不代表能选，这是之前"4 张里禁 2 张"的真正原因。
UPLOAD_MIN_BYTES = 200 * 1024
UPLOAD_MAX_BYTES = 20 * 1024 * 1024


def _add_grain(image, sigma):
    """给图叠一层极轻微的均匀噪点（用于把"怎么压都小"的纯色/白底图抬到体积下限）。

    effect_noise 给的是均值 128 的灰度噪声，相加后减 128 归零偏移，
    只增加高频细节→JPEG 体积上去，但肉眼几乎看不出颗粒（sigma=3 时标准差约 2.8）。
    """
    from PIL import Image, ImageChops

    noise = Image.effect_noise(image.size, float(sigma)).convert("RGB")
    return ImageChops.add(image, noise, scale=1.0, offset=-128)


# ---------------------------------------------------------------------------
# 混实拍图（即梦图 + 平台商品主图混发）2026-12-15 试过一版，**当天撤回**（用户决定不混实拍）。
# 撤回时删掉了：real_photos_for_mix / ratio_value / image_ratio_of / REAL_MIX_RATIO_TOLERANCE，
# enqueue_soutui_image 与 enqueue_buyershow_guanghe 的 mix_real 参数、payload.mix_note、
# api 里的 /api/buyershow/{soutui-image,guanghe} 的 mix_real、前端「混实拍图」下拉。
# 要再启用就看 docs/混实拍图-调试-2026-12-15.md，那里记了当时怎么挑图（只混和画幅同比例的
# 平台实拍图、按 image_clean.noise_score 去促销贴图、追加在最后、混了就整套本地上传）。
def compress_enabled(connection):
    """上传前要不要压图（buyershow_compress，默认 1）。

    坑：设置项存的是 JSON，`0` 读出来是整数 0，`x or "1"` 会把它当「没配」退回 1，
    于是「设 0 关闭压图」永远关不掉（2026-12-15 验 mix_real 时才发现）。
    这里显式判 None，数字 0 / 字符串 "0" / false / off 都算关闭。
    """
    value = db.get_setting(connection, "buyershow_compress", "1")
    return str("1" if value is None else value).strip().lower() not in ("0", "false", "off")


def compress_for_upload(paths, tag, *, max_side=1440, quality=88, name_prefix=""):
    """把要上传的图压成 JPEG，并满足**图片空间的体积上下限**。

    平台弹层原话（2026-12-04 从 RPA 回执里抓到的）：
        「图片要求：最小宽度720；文件大小不低于200KB；文件大小不超过20MB」
    也就是说尺寸达标不等于能选——**低于 200KB 会被判「文件大小不符合要求」**，
    而我们 q88 压出来的图常在 190~205KB 之间抖动，于是同一篇 4 张里有的能选有的不能。
    这里改成：先按目标质量压，再按体积兜底（不够就提质量，超了就降质量），
    实在提不上去就退回原图（原图通常 600KB~5MB，肯定达标）。

    原图仍留在 data/output 里；这里生成的是上传用的临时副本。
    name_prefix 给了就用「<前缀>-<序号>.jpg」命名（搜推本地上传要靠文件名回搜，普通 01.jpg 认不出来）。
    返回 (压缩后路径列表, 说明)。Pillow 不可用或压不动就原样返回，绝不因此挡住发布。
    """
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return list(paths), "没装 Pillow，按原图上传"
    out_dir = Path(db.DATA) / "tmp" / "buyershow-upload" / str(tag or "misc")
    out_dir.mkdir(parents=True, exist_ok=True)
    compressed = []
    before = after = 0
    adjusted = 0          # 为凑体积上下限而返工过的张数（按张计，不按次数）
    for index, path in enumerate(paths, 1):
        source = Path(path)
        name = f"{name_prefix}-{index}.jpg" if name_prefix else f"{index:02d}.jpg"
        target = out_dir / name
        touched = False
        try:
            before += source.stat().st_size
            with Image.open(source) as image:
                image = image.convert("RGB")
                width, height = image.size
                scale = min(1.0, float(max_side) / max(width, height))
                if scale < 1.0:
                    image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))),
                                         Image.LANCZOS)
                image.save(target, "JPEG", quality=quality, optimize=True, progressive=True)
                size = target.stat().st_size
                # ① 低于 200KB 下限：逐档提质量，最大到 100
                if size < UPLOAD_MIN_BYTES:
                    for candidate_quality in (92, 95, 98, 100):
                        if candidate_quality <= quality:
                            continue
                        image.save(target, "JPEG", quality=candidate_quality,
                                   optimize=True, progressive=True)
                        touched = True
                        size = target.stat().st_size
                        if size >= UPLOAD_MIN_BYTES:
                            break
                # ② 还是不够（纯色/白底这类"怎么压都小"）：先加极轻微噪点抬体积，
                #    这样尺寸还能保持原样（sigma=3 就能把纯色图从 9KB 抬到 300KB+，肉眼看不出来）
                for sigma in (3, 5, 8, 12):
                    if size >= UPLOAD_MIN_BYTES:
                        break
                    image = _add_grain(image, sigma)
                    image.save(target, "JPEG", quality=max(92, quality),
                               optimize=True, progressive=True)
                    touched = True
                    size = target.stat().st_size
                # ③ 噪点也不够（极其极端的平图）：边长再放大 25%，最多两轮
                tries = 0
                while size < UPLOAD_MIN_BYTES and tries < 2:
                    tries += 1
                    wide, high = image.size
                    image = image.resize((max(1, int(wide * 1.25)), max(1, int(high * 1.25))),
                                         Image.LANCZOS)
                    image.save(target, "JPEG", quality=95, optimize=True, progressive=True)
                    touched = True
                    size = target.stat().st_size
                # ④ 超过 20MB 上限：逐档降质量
                while size > UPLOAD_MAX_BYTES and quality > 40:
                    quality -= 10
                    image.save(target, "JPEG", quality=quality, optimize=True, progressive=True)
                    touched = True
                    size = target.stat().st_size
            after += target.stat().st_size
            if target.stat().st_size < UPLOAD_MIN_BYTES and source.stat().st_size >= UPLOAD_MIN_BYTES:
                # 实在抬不上去（极端平图）就把原图顶上：原图通常 600KB~5MB，肯定达标
                size_before = target.stat().st_size
                shutil.copyfile(source, target)
                after = after - size_before + target.stat().st_size
                touched = True
            if touched:
                adjusted += 1
            compressed.append(str(target))
        except Exception:  # noqa: BLE001
            # 单张压失败就用原图，不让整篇发布卡住；但文件名要保住前缀，否则上传后搜不回来
            fallback = source
            if name_prefix:
                try:
                    shutil.copyfile(source, target)
                    fallback = target
                except OSError:
                    fallback = source
            compressed.append(str(fallback))
            try:
                after += fallback.stat().st_size
            except OSError:
                pass
    if before <= 0 or after <= 0:
        return list(paths), "压缩前后体积读不到，按原图上传"
    saved = 100 - after * 100 // max(before, 1)
    change = f"{saved}% 省下" if saved >= 0 else f"体积上调 {-saved}%（为满足平台下限）"
    note = (f"{before / 1048576:.1f}MB → {after / 1048576:.1f}MB"
            f"（{change}，最长边 {max_side}px / q{quality}，"
            f"体积区间 {UPLOAD_MIN_BYTES // 1024}KB~{UPLOAD_MAX_BYTES // 1048576}MB")
    if adjusted:
        note += f"，{adjusted} 张为凑体积上下限返工过"
    return compressed, note + "）"


def enqueue_buyershow_guanghe(connection, run_id, product_id, idx, dry_run=True, link_product_id="",
                              picks=None):
    """买家秀 → 光合「发图文」：把这一篇的图 + 文案填进发布编辑器。

    dry_run=True 只填不发（回读校验）；False 才真的点发布。
    picks：选中哪几张（0 起的下标）。不给就是整套 4 张；给就只发这几张（1~4 张）。
    """
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if post is None:
        return None, "没有这一篇"
    if post["publish"] == "soutui_only":
        return None, "合并篇仅用于搜推图文"
    if not dry_run:
        blocked = _post_copy_block(connection, post, _run_shop(connection, run_id))
        if blocked:
            return None, blocked
    if post["regen_plan"]:
        return None, "这篇正在补图或补图未完成，请先完成补图"
    try:
        image_keys = json.loads(post["image_keys"] or "[]")
        topics = json.loads(post["topics"] or "[]")
    except (TypeError, ValueError):
        return None, "图片或话题不是合法 JSON"
    root = Path(db.DATA).resolve().parent
    all_paths = {}
    for index, key in enumerate(image_keys):
        text = str(key or "")
        if text.startswith("local:"):
            target = (root / text.split(":", 1)[1]).resolve()
            if target.is_file():
                all_paths[index] = str(target)
    if not all_paths:
        return None, "本地一张图都没有，先确认出图是否落盘"
    chosen = list(all_paths)
    if picks is not None:
        wanted = []
        for value in picks if isinstance(picks, (list, tuple, set)) else [picks]:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number in all_paths and number not in wanted:
                wanted.append(number)
        if not wanted:
            return None, "勾选的图片下标都无效"
        chosen = sorted(wanted)
    image_paths = [all_paths[index] for index in chosen]
    # 上传文件名带唯一关键词：光合发布时也会把图传进「图片空间」（同一个 sucai-selector-ng 素材库），
    # 名字里没有关键词的话，搜推那一步就认不出这些图，只好再传一遍（2026-12-03 就是这么重复传的）。
    # 现在光合这边就用同一套关键词命名并写回 space_keyword，搜推可以直接按名字搜回来、零上传。
    full_set = chosen == list(range(len(image_keys)))
    kanban_keyword = soutui_upload_keyword(run_id, product_id, idx, post["image_revision"])
    if full_set:
        kanban_keyword = str(post["space_keyword"] or "").strip() or kanban_keyword
    else:
        kanban_keyword += "s" + "".join(str(index + 1) for index in chosen)
    # 上传前压图：原图 4×5MB 传 20~40 秒，压完 300~500KB/张、3~5 秒
    compress_note = "未压缩"
    if compress_enabled(connection):
        max_side = int(db.get_setting(connection, "buyershow_compress_side", 1440) or 1440)
        quality = int(db.get_setting(connection, "buyershow_compress_quality", 88) or 88)
        image_paths, compress_note = compress_for_upload(
            image_paths, f"{run_id}-{product_id}-p{idx}",
            max_side=max(720, min(4096, max_side)), quality=max(60, min(95, quality)),
            name_prefix=kanban_keyword)
    if full_set and not str(post["space_keyword"] or "").strip():
        connection.execute(
            "UPDATE buyershow_posts SET space_keyword=?, updated_at=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (kanban_keyword, db.now(), run_id, str(product_id), int(idx)))
    # 2026-12-19：话题曾经重复两遍 —— 这里用 guanghe_caption 把话题拼进正文，扩展那边
    # （background.js runContentPublish）又按 task.tags 拼了一遍，光合正文就出现
    # 「… #简约 #羽绒服 …」两行。改成：正文只给纯正文（顺手去掉正文里自带的话题），
    # 话题一律走 task.tags 由扩展追加一次。
    caption = buyershow.strip_topics(str(post["body"] or ""))[:1000]
    # 「关联商品」可以和出图商品不同：图是给 A 拍的，但要挂到 B 上发（运营会给这个 ID）
    link_id = str(link_product_id or product_id)
    payload = {
        "module": "content",
        "shop_id": "",
        "task_id": "",
        "product_id": link_id,
        "do_submit": not bool(dry_run),
        "declaration": "含AI生成内容",
        "form": "image",
        "prefer_upload": True,
        "topic": guanghe_topic(connection),
        "image_paths": image_paths,
        "compress_note": compress_note,
        # 这批图在图片空间里的关键词（文件名前缀）：搜推图文按它直接搜回来，不用重传
        "space_keyword": kanban_keyword,
        "link_product_id": link_id,
        "buyershow": {"run_id": run_id, "product_id": str(product_id), "idx": int(idx),
                      "link_product_id": link_id},
        "task": {"title": str(post["title"] or "")[:30], "caption": caption,
                 "tags": [str(item) for item in topics][:10], "product_id": link_id},
    }
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    payload["shop_id"] = run["shop_id"] if run else ""
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'content_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, payload["shop_id"],
         json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    connection.execute(
        "UPDATE buyershow_posts SET publish=?, space_state=?, space_rpa=?, pick=?, updated_at=?"
        " WHERE run_id=? AND product_id=? AND idx=?",
        ("guanghe_selfcheck" if dry_run else "guanghe_publishing", "queued", rpa_id,
         json.dumps(chosen), db.now(), run_id, str(product_id), int(idx)))
    db.log(connection, payload["shop_id"], "rpa",
           "买家秀 · 光合图文" + ("（自检填充）" if dry_run else "（发布）"), "排队",
           detail=f"{product_id} 第 {idx} 篇｜{len(image_paths)} 张（{compress_note}）"
                  f"｜关联商品 {link_id}｜标题 {len(payload['task']['title'])} 字")
    return rpa_id, ""


def enqueue_buyershow_guanghe_video(connection, run_id, product_id, idx, dry_run=True,
                                    link_product_id=""):
    """买家秀的视频 → 光合「发视频」：填视频 + 封面 + 文案 + 话题 + 商品。

    dry_run=True 只填不发。
    """
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if post is None:
        return None, "没有这一篇"
    if not dry_run:
        blocked = _post_copy_block(connection, post, _run_shop(connection, run_id))
        if blocked:
            return None, blocked
    video_key = str(post["video_key"] or "")
    if not video_key.startswith("local:"):
        return None, "这一篇还没生成视频"
    root = Path(db.DATA).resolve().parent
    video_path = (root / video_key.split(":", 1)[1]).resolve()
    if not video_path.is_file():
        return None, f"视频文件不见了：{video_path.name}"
    cover = ""
    try:
        keys = json.loads(post["image_keys"] or "[]")
        picks = json.loads(post["pick"] or "[]")
    except (TypeError, ValueError):
        keys, picks = [], []
    order = picks or list(range(len(keys)))
    for index in order:
        if 0 <= int(index) < len(keys):
            candidate = (root / str(keys[int(index)]).split(":", 1)[1]).resolve()
            if candidate.is_file():
                cover = str(candidate)
                break
    try:
        topics = json.loads(post["topics"] or "[]")
    except (TypeError, ValueError):
        topics = []
    link_id = str(link_product_id or product_id)
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    shop_id = str(dict(run)["shop_id"]) if run is not None else ""
    payload = {
        "module": "content",
        "shop_id": shop_id,
        "task_id": "",
        "product_id": link_id,
        "do_submit": not bool(dry_run),
        "declaration": "含AI生成内容",
        "form": "video",
        "topic": guanghe_topic(connection),
        "video_path": str(video_path),
        "cover_path": cover,
        "link_product_id": link_id,
        "buyershow": {"run_id": run_id, "product_id": str(product_id), "idx": int(idx),
                      "link_product_id": link_id, "kind": "video"},
        "task": {"title": str(post["title"] or "")[:30],
                 # 话题只走 tags（扩展会追加一次）；这里再拼一次就会在光合正文里出现两遍
                 "caption": buyershow.strip_topics(str(post["body"] or ""))[:1000],
                 "tags": [str(item) for item in topics][:10], "product_id": link_id},
    }
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'content_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    connection.execute(
        "UPDATE buyershow_posts SET publish=?, error='', updated_at=?"
        " WHERE run_id=? AND product_id=? AND idx=?",
        ("video_publishing" if not dry_run else "video_selfcheck", db.now(),
         run_id, str(product_id), int(idx)))
    db.log(connection, shop_id, "rpa",
           "买家秀 · 光合发视频" + ("（自检填充）" if dry_run else "（发布）"), "排队",
           detail=f"{product_id} 第 {idx} 篇｜{video_path.name}｜关联商品 {link_id}")
    return rpa_id, ""


def enqueue_buyershow_main_video(connection, run_id, product_id, idx, resume_uploaded=False,
                                 upload_title="", upload_covers=(), upload_card_key=""):
    """买家秀的视频 → 千牛素材中心「主图视频位」（复用 attach_basic_video）。"""
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if post is None:
        return None, "没有这一篇"
    video_key = str(post["video_key"] or "")
    if not video_key.startswith("local:"):
        return None, "这一篇还没生成视频"
    root = Path(db.DATA).resolve().parent
    video_path = (root / video_key.split(":", 1)[1]).resolve()
    if not video_path.is_file():
        return None, f"视频文件不见了：{video_path.name}"
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    shop_id = str(dict(run)["shop_id"]) if run is not None else ""
    video_name = f"{product_id}-{idx}-{video_path.stem}"[:40]
    rpa_id = enqueue_attach_basic_video(connection, shop_id, str(product_id), str(video_path),
                                        task_id="", video_name=video_name, resume_uploaded=resume_uploaded,
                                        upload_title=upload_title, upload_covers=upload_covers,
                                        upload_card_key=upload_card_key)
    connection.execute(
        "UPDATE buyershow_posts SET publish='main_video_queued', error='', updated_at=?"
        " WHERE run_id=? AND product_id=? AND idx=?", (db.now(), run_id, str(product_id), int(idx)))
    db.log(connection, shop_id, "rpa", "买家秀 · 主图视频位", "排队",
           detail=f"{product_id}｜{video_name}｜{rpa_id[:8]}")
    return rpa_id, ""


def enqueue_gemini_video(connection, shop_id, run_id, product_id, idx, image_path, prompt,
                         timeout_min=8, download_dir=""):
    """走 Gemini 网页（扩展 RPA）生成视频：上传首帧 → 填提示词 → 等出片 → 下载。"""
    conversation = str(db.get_setting(connection, "gemini_conversation_url", "") or "").strip()
    payload = {"module": "content", "shop_id": shop_id, "run_id": run_id,
               "product_id": str(product_id), "idx": int(idx),
               "url": "https://gemini.google.com/app",
               "conversation_url": conversation,
               "image_path": str(image_path), "prompt": str(prompt or "")[:1500],
               "timeout_min": int(timeout_min), "download_dir": str(download_dir or "")}
    # 把图放进 Windows 剪贴板：扩展会用真实 Ctrl+V 粘贴（伪造事件 Gemini 不认）
    try:
        from . import clipboard as clipboard_module

        ok, note = clipboard_module.set_image(image_path)
        payload["clipboard_ok"] = bool(ok)
        payload["clipboard_note"] = str(note)[:120]
    except Exception as error:  # noqa: BLE001
        payload["clipboard_ok"] = False
        payload["clipboard_note"] = str(error)[:120]
    # 图片压成 base64 一起下发（备用通道）
    try:
        import base64
        import io as _io
        from PIL import Image

        with Image.open(image_path) as image:
            image = image.convert("RGB")
            image.thumbnail((1024, 1024))
            buffer = _io.BytesIO()
            image.save(buffer, "JPEG", quality=88, optimize=True)
        payload["image_base64"] = base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001
        payload["image_base64"] = ""
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'gemini_video', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · Gemini 生视频", "排队",
           detail=f"{product_id} 第 {idx} 篇｜{Path(image_path).name}")
    return rpa_id


def finish_gemini_video(connection, row, result):
    """Gemini 网页流程的回执：把下载目录里最新的 mp4 收进批次目录 → 归档 → 登记仓库。"""
    from . import archive as archive_module
    from . import videos as videos_module

    payload = json.loads(row["payload"] or "{}")
    facts = (result or {}).get("facts") or {}
    state = str((result or {}).get("state") or "failed")
    message = str((result or {}).get("message") or "")
    tab_url = str(facts.get("tab_url") or "")
    if tab_url.startswith("https://gemini.google.com/app/"):
        db.set_setting(connection, "gemini_conversation_url", tab_url)
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    idx = int(payload.get("idx") or 0)
    download_dir = Path(str(payload.get("download_dir") or ""))
    saved_path = Path()
    if state == "ok" and download_dir.is_dir():
        candidates = sorted((path for path in download_dir.glob("*.mp4")),
                            key=lambda path: path.stat().st_mtime, reverse=True)
        if candidates:
            folder = Path(db.DATA) / "output" / "buyershow" / run_id / "video"
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{product_id}-p{idx}.mp4"
            try:
                if target.exists():
                    target.unlink()
                candidates[0].replace(target)
                saved_path = target
            except OSError:
                saved_path = Path()
    ok = saved_path.is_file()
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if ok else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000],
                        db.now(), row["rpa_id"]))
    if ok and run_id:
        relative = saved_path.relative_to(Path(db.DATA).resolve().parent).as_posix()
        key = f"local:{relative}"
        archive_dir = ""
        try:
            info = archive_module.archive_images(connection, shop_id=str(row["shop_id"] or ""),
                                                product_id=product_id, paths=[saved_path],
                                                run_id=run_id)
            archive_dir = str(info.get("dir") or "")
        except Exception:  # noqa: BLE001
            archive_dir = ""
        connection.execute(
            "UPDATE buyershow_posts SET video_key=?, video_status='ready', video_archive_dir=?,"
            " error='', updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
            (key, archive_dir, db.now(), run_id, product_id, idx))
        try:
            videos_module.register(connection, path=key, run_id=run_id, product_id=product_id,
                                   idx=idx, archive_dir=archive_dir, source="gemini_web",
                                   prompt=str(payload.get("prompt") or ""), note="Gemini 网页生成")
        except Exception:  # noqa: BLE001
            pass
        db.log(connection, row["shop_id"], "rpa", "买家秀 · Gemini 生视频", "完成",
               detail=f"{product_id} 第 {idx} 篇｜{saved_path.name}｜"
                      f"{saved_path.stat().st_size // 1024}KB")
    else:
        connection.execute(
            "UPDATE buyershow_posts SET video_status='failed', error=?, updated_at=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (message[:180] or "Gemini 没出片", db.now(), run_id, product_id, idx))
        db.log(connection, row["shop_id"], "rpa", "买家秀 · Gemini 生视频", "失败",
               detail=message[:300])
    return ok, message[:200]


def enqueue_soutui_image(connection, run_id, product_id, idx, dry_run=False, picks=None,
                         link_product_id=""):
    """买家秀 → 搜推素材「发图文」：发布素材 ▾ → 发图文 → 抽屉里上传图片 + 标题 + 描述 → 确认。

    dry_run=True 只填不发。picks 是图片下标（0 起），不给就整套 4 张。
    """
    identity = (run_id, str(product_id), int(idx))
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        identity).fetchone()
    if post is None:
        return None, "没有这一篇"
    merged = post["publish"] == "soutui_only"
    if merged:
        if link_product_id and str(link_product_id) != identity[1]:
            return None, "合并篇只能关联原商品"
        if post["soutui_status"] == "published" or buyershow.soutui_image_pending(connection, identity):
            return None, "合并篇已发布或已有搜推任务，请刷新查看"
    if not dry_run:
        blocked = _post_copy_block(connection, post, _run_shop(connection, run_id), include_topics=False)
        if blocked:
            return None, blocked
    if post["regen_plan"]:
        return None, "这篇正在补图或补图未完成，请先完成补图"
    try:
        image_keys = json.loads(post["image_keys"] or "[]")
    except (TypeError, ValueError):
        return None, "图片不是合法 JSON"
    root = Path(db.DATA).resolve().parent
    # 保留图墙原始下标，缺文件、只勾部分和压缩改名都不应改变原图号。
    all_paths = {}
    for index, key in enumerate(image_keys):
        text = str(key or "")
        if text.startswith("local:"):
            target = (root / text.split(":", 1)[1]).resolve()
            if target.is_file():
                all_paths[index] = str(target)
    if not all_paths:
        return None, "本地一张图都没有，先确认出图是否落盘"
    chosen = list(all_paths)
    if merged:
        chosen = list(range(len(image_keys))) if picks is None else picks
        if (not isinstance(chosen, (list, tuple)) or
                not buyershow.SOUTUI_MIN_IMAGES <= len(chosen) <= buyershow.SOUTUI_MAX_IMAGES
                or any(type(index) is not int or index not in all_paths for index in chosen)
                or len(set(chosen)) != len(chosen)):
            return None, "合并篇需要勾选 3–9 张有效的本地图片"
        chosen = sorted(chosen)
        if buyershow.soutui_ai_flags(post).intersection(index + 1 for index in chosen):
            return None, "请取消勾选合并篇中被标为疑似劣质 AI 的图片"
    elif picks is not None:
        wanted = []
        for value in picks if isinstance(picks, (list, tuple, set)) else [picks]:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number in all_paths and number not in wanted:
                wanted.append(number)
        if not wanted:
            return None, "勾选的图片下标都无效"
        chosen = sorted(wanted)
    image_paths = [all_paths[index] for index in chosen]
    if not dry_run and len(image_paths) < 3:
        return None, "搜推发布至少需要 3 张图，请先补图或调整勾选"
    space_keyword = str(post["space_keyword"] or "").strip()
    # 图片空间里没有这批图（没走过光合上传）→ 只能本地上传；
    # 本地文件名带唯一前缀，传完在弹层里按文件名搜回来，勾选不会勾到别人的图
    upload_nonce = uuid4().hex[:12] if merged else ""
    keyword = (f"搜推{upload_nonce}" if merged
               else soutui_upload_keyword(run_id, product_id, idx, post["image_revision"]))
    if merged:
        space_keyword = ""
    local_keyword = "" if space_keyword else keyword
    # 子集压缩后会从 1 重新编号，不能按整套的关键词复用图片空间中的旧文件。
    if not merged and chosen != list(range(len(image_keys))):
        space_keyword = ""
        local_keyword = keyword + "s" + "".join(
            str(index + 1) for index in chosen)
    compress_note = "未压缩"
    upload_tag = f"{run_id}-{product_id}-p{idx}"
    if merged:
        upload_tag = f"merge-{upload_nonce}"
    if compress_enabled(connection):
        max_side = int(db.get_setting(connection, "buyershow_compress_side", 1440) or 1440)
        quality = int(db.get_setting(connection, "buyershow_compress_quality", 88) or 88)
        image_paths, compress_note = compress_for_upload(
            image_paths, upload_tag,
            max_side=max(720, min(4096, max_side)), quality=max(60, min(95, quality)),
            name_prefix=local_keyword)
    elif local_keyword and not merged:
        # 关掉压缩时也要带唯一文件名，否则图片空间里认不出这几张
        compress_note = "未压缩（文件名没改，本地上传后可能认不出勾选）"
    if merged:
        # 压缩关闭或回退原文件时，仍给选图器提供逐张可识别的文件名。
        upload_dir = Path(db.DATA) / "tmp" / "buyershow-upload" / upload_tag
        try:
            upload_dir.mkdir(parents=True, exist_ok=True)
            named_paths = []
            for position, path in enumerate(image_paths, 1):
                source = Path(path)
                suffix = source.suffix.lower()
                if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
                    return None, f"合并篇第 {chosen[position - 1] + 1} 张图片格式不支持"
                target = upload_dir / f"{local_keyword}-{position}{suffix}"
                if source != target:
                    shutil.copyfile(source, target)
                named_paths.append(str(target))
        except OSError:
            return None, "合并篇的本地图片读取失败，请检查原图后重试"
        image_paths = named_paths
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                             (run_id,)).fetchone()
    shop_id = str(dict(run)["shop_id"]) if run is not None else ""
    link_id = str(link_product_id or product_id)
    payload = {"module": "content", "shop_id": shop_id, "product_id": link_id,
               "form": "image", "image_paths": image_paths, "compress_note": compress_note,
               "image_numbers": [index + 1 for index in chosen],
               # 图片空间里这批图的关键词（光合上传时打的），有它就能直接在素材库搜出来，不用重传
               "space_keyword": space_keyword,
               # 没有关键词时的本地上传文件名前缀（弹层里按它搜回来）
               "local_keyword": local_keyword, "local_upload": bool(local_keyword),
               # 搜推图文：标题和正文都不带话题（话题只走光合），任务书 §4
               "title": buyershow.soutui_copy(post["title"], post["body"])[0],
               "caption": buyershow.soutui_copy(post["title"], post["body"])[1],
               "confirm": not bool(dry_run), "link_product_id": link_id,
               # 抽屉是「常驻 iframe」：上一轮折腾过的实例会变成僵尸（点上传区/添加商品有反应但
               # 弹层不挂载），所以每篇都先刷新素材中心，从干净页面开始（约 8 秒）
               "reload_first": True,
               "buyershow": {"run_id": run_id, "product_id": str(product_id), "idx": int(idx)},
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    if merged:
        if not connection.in_transaction:
            connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT soutui_status, soutui_detail FROM buyershow_posts"
            " WHERE run_id=? AND product_id=? AND idx=?", identity).fetchone()
        if (current is None or current["soutui_status"] == "published"
                or buyershow.soutui_image_pending(connection, identity)):
            return None, "合并篇已发布或已有搜推任务，请刷新查看"
        if buyershow.soutui_ai_flags(current).intersection(index + 1 for index in chosen):
            return None, "合并篇的图片检测结果已变化，请刷新后重选"
        payload["require_exact_images"] = True
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_image', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "搜推素材 · 发图文", "排队",
           detail=f"商品 {link_id}｜第 {idx} 篇｜{len(image_paths)} 张"
                  f"（{compress_note}）｜"
                  f"{f'本地上传 {local_keyword}' if local_keyword else f'图片空间搜 {space_keyword}'}"
                  f"｜{'提交' if not dry_run else '不提交'}")
    return rpa_id, None


def enqueue_soutui_delete(connection, run_id, product_id, idx):
    """删掉一篇已发布的搜推图文（2026-12-25）。

    只认「发布时记下的 soutui_content_id」——旧发布没记 contentId，不在这里处理。
    调平台接口 mtop.taobao.spongebob.item.material.delete {contentId, contentType:"article"}。
    """
    identity = (run_id, str(product_id), int(idx))
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?", identity).fetchone()
    if post is None:
        return None, "没有这一篇"
    if str(post["soutui_status"] or "") != "published":
        return None, "只有已发布的搜推篇才能删"
    content_id = str(post["soutui_content_id"] or "").strip()
    if not content_id.isdigit():
        return None, "这篇没有 contentId（旧发布不处理），不能删"
    pending = connection.execute(
        "SELECT rpa_id FROM rpa_queue WHERE action='soutui_delete' AND status IN ('queued','claimed')"
        " AND json_extract(payload,'$.run_id')=? AND json_extract(payload,'$.product_id')=?"
        " AND json_extract(payload,'$.idx')=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if pending:
        return pending["rpa_id"], "这一篇已有删除任务在排队"
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    shop_id = str(run["shop_id"]) if run is not None else ""
    payload = {"shop_id": shop_id, "run_id": run_id, "product_id": str(product_id), "idx": int(idx),
               "content_id": content_id}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_delete', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "搜推素材 · 删除", "排队",
           detail=f"商品 {product_id}｜第 {idx} 篇｜contentId={content_id}")
    return rpa_id, None


def enqueue_soutui_video_post(connection, run_id, product_id, idx, dry_run=False):
    """买家秀的成片 → 搜推素材「发视频」：发布素材 ▾ → 发视频 → 抽屉上传 + 标题 + 描述 → 确认。

    dry_run=True 只填不发；成片与文案直接取该篇的 video_key / title / body。
    """
    post = connection.execute(
        "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
        (run_id, str(product_id), int(idx))).fetchone()
    if post is None:
        return None, "没有这一篇"
    if not dry_run:
        blocked = _post_copy_block(connection, post, _run_shop(connection, run_id), include_topics=False)
        if blocked:
            return None, blocked
    video_key = str(post["video_key"] or "")
    if not video_key.startswith("local:"):
        return None, "这一篇还没生成视频"
    root = Path(db.DATA).resolve().parent
    video_path = (root / video_key.split(":", 1)[1]).resolve()
    if not video_path.is_file():
        return None, f"视频文件不见了：{video_path.name}"
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                             (run_id,)).fetchone()
    shop_id = str(dict(run)["shop_id"]) if run is not None else ""
    rpa_id = enqueue_soutui_video(connection, shop_id, str(product_id), str(video_path),
                                 title=str(post["title"] or "")[:20],
                                 caption=str(post["body"] or "")[:1000],
                                 confirm=not bool(dry_run))
    return rpa_id, (None if rpa_id else "文案面料检查没过，已拦下")


def enqueue_guanghe_video_file(connection, shop_id, product_id, video_path, cover_path="",
                               title="", caption="", topics=(), dry_run=False,
                               link_product_id=""):
    """本地视频直接发光合「发视频」（不依赖买家秀批次）。

    与 `enqueue_buyershow_guanghe_video` 的区别：视频、封面、文案都由调用方给，
    不去 buyershow_posts 里取 —— 视频仓库导入的本地视频走这条。
    """
    source = Path(str(video_path or ""))
    if not source.is_file():
        return None, f"视频文件不存在：{source.name}"
    if not dry_run:
        blocked = copy_block(connection, shop_id, product_id, title, caption, topics)
        if blocked:
            return None, blocked
    cover = str(cover_path or "")
    if cover and not Path(cover).is_file():
        cover = ""
    link_id = str(link_product_id or product_id)
    payload = {
        "module": "content",
        "shop_id": shop_id,
        "task_id": "",
        "product_id": link_id,
        "do_submit": not bool(dry_run),
        "declaration": "含AI生成内容",
        "form": "video",
        "topic": guanghe_topic(connection),
        "video_path": str(source),
        "cover_path": cover,
        "link_product_id": link_id,
        "buyershow": {"run_id": "", "product_id": str(product_id), "idx": 0,
                      "link_product_id": link_id, "kind": "video", "source": "local_import"},
        "task": {"title": str(title or "")[:30],
                 # 同上：正文不带话题，话题只走 tags（扩展追加一次），否则光合正文里会重复
                 "caption": buyershow.strip_topics(str(caption or ""))[:1000],
                 "tags": [str(item) for item in (topics or [])][:10], "product_id": link_id},
    }
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'content_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "光合 · 发视频（本地导入）",
           "排队", detail=f"商品 {product_id}｜{source.name}｜{'提交' if not dry_run else '只填不发'}")
    return rpa_id, None


def enqueue_soutui_video(connection, shop_id, product_id, video_path, title="", caption="",
                        confirm=False):
    """搜推素材 → 发视频：发布素材 ▾ → 发视频 → 抽屉上传视频 + 标题 + 描述 → 确认。

    只返回 rpa_id；要真提交（confirm）而文案面料检查不过时返回 None（原因见 copy_block / 日志）。
    """
    if confirm and copy_block(connection, shop_id, product_id, title, caption):
        return None
    payload = {"module": "content", "shop_id": shop_id, "product_id": str(product_id),
               "video_path": str(video_path or ""), "title": str(title or "")[:20],
               "caption": str(caption or "")[:1000], "confirm": bool(confirm),
               "reload_first": True,
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_video', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "搜推素材 · 发视频", "排队",
           detail=f"商品 {product_id}｜{Path(video_path).name if video_path else '无视频'}"
                  f"｜{'提交' if confirm else '不提交'}")
    return rpa_id


def finish_soutui_video(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    # 买家秀篇的搜推发布状态单独记一列，不影响「光合已发布」
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    ref = payload.get("buyershow") or {}
    auto_status = ""
    if ref.get("run_id"):
        submitted = bool(((result or {}).get("facts") or {}).get("submitted"))
        confirm = bool(payload.get("confirm"))
        message = str((result or {}).get("message") or "")
        if confirm:
            if "坑位已满" in message:
                # 商品搜推坑位已满：平台不让再挂这个商品，再排队也没用（先到平台侧删旧素材腾坑）
                status = "slot_full"
            else:
                status = "published" if (state == "ok" and submitted) else "failed"
        else:
            status = "selfcheck"
        detail = buyershow.soutui_detail(status, payload, result or {})
        if payload.get("require_exact_images") and status != "published":
            previous = connection.execute(
                "SELECT soutui_status, soutui_detail FROM buyershow_posts"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (ref["run_id"], str(ref.get("product_id") or ""), int(ref.get("idx") or 0))).fetchone()
            # 只自检已选图片时，不能把未送检图片之前的劣质标记清掉。
            excluded = (buyershow.soutui_ai_flags(previous) - set(payload["image_numbers"])
                        if previous else set())
            if excluded:
                parsed = json.loads(detail or "{}")
                images = parsed.setdefault("images", {})
                images.update({str(number): "疑似劣质 AI" for number in sorted(excluded)})
                if not parsed.get("reason"):
                    numbers = "、".join(str(number) for number in sorted(excluded))
                    parsed["reason"] = f"第 {numbers} 张疑似劣质 AI"
                detail = json.dumps(parsed, ensure_ascii=False)
        connection.execute(
            "UPDATE buyershow_posts SET soutui_status=?, soutui_at=?, updated_at=?, soutui_detail=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (status, db.now(), db.now(), detail, ref["run_id"], str(ref.get("product_id") or ""),
             int(ref.get("idx") or 0)))
        auto_status = status
        # 2026-12-25：发布回执里带了平台 contentId 就记下来（以后删搜推帖/删单图靠它）
        content_id = str(((result or {}).get("facts") or {}).get("content_id") or "").strip()
        if content_id.isdigit():
            connection.execute(
                "UPDATE buyershow_posts SET soutui_content_id=?"
                " WHERE run_id=? AND product_id=? AND idx=?",
                (content_id, ref["run_id"], str(ref.get("product_id") or ""), int(ref.get("idx") or 0)))
    label = ("搜推素材 · 发图文" if str(row.get("action") or "") == "soutui_image"
             else "搜推素材 · 坑位探测" if str(row.get("action") or "") == "soutui_slots"
             else "搜推素材 · 发视频")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state in ("ok", "needs_review") else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:60000], db.now(),
                        row["rpa_id"]))
    # 搜推图文被打回 / 失败 → 自动处理（去掉劣质图重发、重出坏图、原样重发一次）
    if str(row.get("action") or "") == "soutui_image" and auto_status:
        try:
            done = buyershow.soutui_auto_after(connection, payload, result or {}, auto_status)
            if done and done != "done":
                post = connection.execute(
                    "SELECT auto_fix FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
                    (ref["run_id"], str(ref.get("product_id") or ""), int(ref.get("idx") or 0))).fetchone()
                note = json.loads((post["auto_fix"] if post else "") or "{}").get("note", "")
                db.log(connection, row["shop_id"], "rpa", "搜推素材 · 自动处理",
                       {"drop": "去掉劣质图重发", "regen": "重新生图", "retry": "失败重发"}.get(done, "需人工"),
                       detail=f"{ref.get('product_id')} 第 {ref.get('idx')} 篇｜{note}"[:300])
        except Exception:  # noqa: BLE001 - 自动处理出错不能影响回执落库
            LOGGER.error("搜推自动处理异常\n%s", traceback.format_exc())
    db.log(connection, row["shop_id"], "rpa", label,
           "成功" if state == "ok" else ("需人工核对" if state == "needs_review" else "失败"),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def finish_soutui_delete(connection, row, result):
    """删搜推帖的回执：成功 → soutui_status='deleted'（可再手动发；自动排期不会再发它）。"""
    state = str((result or {}).get("state") or "failed")
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    message = str((result or {}).get("message") or "")
    ok = state == "ok"
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if ok else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    if ok and run_id:
        connection.execute(
            "UPDATE buyershow_posts SET soutui_status='deleted', soutui_at=?, updated_at=?, soutui_detail=?"
            " WHERE run_id=? AND product_id=? AND idx=?",
            (db.now(), db.now(), json.dumps({"reason": message or "已从搜推删除"}, ensure_ascii=False),
             run_id, product_id, idx))
    db.log(connection, row["shop_id"], "rpa", "搜推素材 · 删除",
           "成功" if ok else "失败", detail=message[:300])
    return ok, message[:200]


def enqueue_page_mtop(connection, shop_id, api, data=None, *, url="", version="1.0", kind="GET",
                      timeout=20000, fix_title=""):
    """诊断：让扩展在素材中心页面里用 lib.mtop 打一个任意接口（只读）。

    fix_title=商品ID 时：回执里的商品标题会写回素材库 manifest（采集拿到「商品详情」这种
    占位标题时自动补回真标题，2026-12-19）。
    """
    payload = {"api": str(api), "data": data if isinstance(data, dict) else {}, "url": str(url or ""),
               "version": str(version or "1.0"), "type": str(kind or "GET"), "timeout": int(timeout)}
    if fix_title:
        payload["fix_title"] = str(fix_title)
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'page_mtop', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "页面接口探测", "排队", detail=f"{payload['api']}｜{json.dumps(payload['data'], ensure_ascii=False)[:220]}")
    return rpa_id


def finish_page_mtop(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:120000], db.now(),
                        row["rpa_id"]))
    message = str((result or {}).get("message") or "")
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    fixed = ""
    if state == "ok" and payload.get("fix_title"):
        # 采集标题是占位词时，用商品详情接口的标题补回素材库
        facts = (result or {}).get("facts") or {}
        try:
            parsed = json.loads(facts.get("response") or "{}")
        except ValueError:
            parsed = {}
        title = str((((parsed.get("data") or {}).get("item") or {}).get("title")) or "").strip()
        if title and flow.set_browser_materials_title(payload["fix_title"], row["shop_id"], title):
            fixed = f"｜已补回标题「{title[:40]}」"
            message = f"{message}{fixed}"
            db.log(connection, row["shop_id"], "rpa", "采集商品素材 · 补标题", "成功",
                   detail=f"{payload['fix_title']} → {title[:80]}")
        elif title:
            db.log(connection, row["shop_id"], "rpa", "采集商品素材 · 补标题", "跳过",
                   detail=f"{payload['fix_title']} 接口有标题「{title[:40]}」但素材库里没有这个商品的 manifest")
    db.log(connection, row["shop_id"], "rpa", "页面接口探测",
           "成功" if state == "ok" else "失败", detail=message[:300])
    return state == "ok", message[:200]


def enqueue_flywheel_slots(connection, shop_id, product_ids, day, *, preflight=False):
    """让执行端从千牛素材中心页面批量读取商品坑位。"""
    payload = {"shop_id": shop_id, "day": day, "product_ids": list(product_ids), "preflight": preflight,
               **flywheel.validate_shop(connection, shop_id)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'flywheel_slots', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "图文飞轮 · 坑位快照", "排队",
           detail=f"{day} 共 {len(product_ids)} 个商品")
    return rpa_id


def finish_flywheel_slots(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    try:
        payload = json.loads(row["payload"] or "{}")
    except ValueError:
        payload = {}
    facts = (result or {}).get("facts") or {}
    rows = facts.get("slots") or []
    detail = str((result or {}).get("message") or "")
    if state == "ok" and facts.get("channel") == "material_center_ui":
        try:
            expected = {str(pid) for pid in payload["product_ids"]}
            if (facts.get("shop_id") != row["shop_id"] or facts.get("day") != payload["day"]
                    or "".join(str(facts.get("verified_shop_name") or "").split())
                    != "".join(str(payload["shop_name"]).split())):
                raise ValueError("页面回执的日期或店铺与任务不匹配")
            if len(rows) != len(expected) or flywheel.slot_availability(rows, expected).keys() != expected:
                raise ValueError("页面回执没有覆盖全部待查商品")
        except (KeyError, TypeError, ValueError) as error:
            state, detail = "failed", f"坑位回执无效：{error}"
            result = {**result, "state": state, "message": detail}
    if state == "ok" and not payload.get("preflight"):
        try:
            path, written = flywheel.write_slots(
                payload.get("shop_id"), payload.get("day"), rows)
            detail = f"写入 {written} 个商品坑位 → {path.as_posix()}"
        except (ValueError, OSError) as error:
            state, detail = "failed", f"坑位快照写文件失败：{error}"
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:60000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "图文飞轮 · 坑位快照",
           "成功" if state == "ok" else "失败", detail=detail[:400])
    return state == "ok", detail[:200]


def enqueue_flywheel_categories(connection, shop_id, day, *, shop_name, platform_shop_id, automatic=True,
                                product_ids=None, mode=""):
    recent = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    existing = connection.execute(
        "SELECT rpa_id FROM rpa_queue WHERE shop_id=? AND action='flywheel_categories'"
        " AND json_extract(payload,'$.day')=? AND (status IN ('queued','claimed') OR (? AND updated_at>=?))"
        " ORDER BY created_at DESC LIMIT 1", (shop_id, day, automatic, recent)).fetchone()
    if existing:
        return existing["rpa_id"]
    rpa_id = uuid4().hex
    payload = {"shop_id": shop_id, "day": day, "shop_name": shop_name, "platform_shop_id": platform_shop_id}
    # 2026-12-21：带 product_ids 时扩展只查这些商品的标签+坑位（整表 807 页会被千牛打断）
    ids = [str(one) for one in (product_ids or []) if str(one or "").strip()]
    if ids:
        payload["product_ids"] = ids
        payload["mode"] = "tags+gmv"      # 四分类筛选 + GMV 达标补充（2026-12-21 合并两种拉法）
    elif mode:
        payload["mode"] = str(mode)
    stamp = db.now()
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'flywheel_categories', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), stamp, stamp))
    return rpa_id


def enqueue_flywheel_export(connection, shop_id, day, *, shop_name, platform_shop_id, automatic=True):
    """素材中心「导出数据」：扩展按 5 个分类条件各建一次导出任务，拿到 fileUrl 回传，中台下载落盘。

    2026-12-23 抓包确认：走 download.task.create/status 两个接口，不碰会被限流的 item.list。
    """
    recent = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    existing = connection.execute(
        "SELECT rpa_id FROM rpa_queue WHERE shop_id=? AND action='flywheel_export'"
        " AND json_extract(payload,'$.day')=? AND (status IN ('queued','claimed') OR (? AND updated_at>=?))"
        " ORDER BY created_at DESC LIMIT 1", (shop_id, day, automatic, recent)).fetchone()
    if existing:
        return existing["rpa_id"]
    rpa_id = uuid4().hex
    payload = {"shop_id": shop_id, "day": day, "shop_name": shop_name,
               "platform_shop_id": platform_shop_id,
               "exports": [{"prefix": prefix, "condition": condition, "statWindow": stat_window}
                           for prefix, condition, stat_window in flywheel.EXPORT_CONDITIONS]}
    stamp = db.now()
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'flywheel_export', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), stamp, stamp))
    return rpa_id


def _download(url, timeout=60):
    """下载导出文件（OSS 签名链接，约 2 分钟过期，必须在拿到后马上取）。"""
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def finish_flywheel_export(connection, row, result, *, download=None):
    """收导出回执：把每张表的 fileUrl 下载下来，按前缀存盘，再合并成当天 categories.csv。

    2026-12-23 实测教训：合并阶段抛异常会让 /api/rpa/<id>/result 直接 500、事务回滚，
    文件已经落盘但任务永远停在「执行中」。所以这里一律兜住异常 —— 任务必须有终态，
    而且要把「哪张表为什么没进来」写进回执，运营才不会对着一个卡住的队列发呆。
    """
    payload = json.loads(row["payload"] or "{}")
    facts = result.get("facts") or {}
    ok = result.get("state") == "ok"
    detail = str(result.get("message") or "")
    day = str(payload.get("day") or "")
    if str(row.get("status") or "") == "cancelled":
        detail = "导出任务已取消，回执不再落盘"
    elif ok:
        exports = [item for item in (facts.get("exports") or []) if isinstance(item, dict)]
        fetch = download or _download
        saved, failed, missing = [], [], []
        for item in exports:
            prefix = str(item.get("prefix") or "全量")
            if not item.get("fileUrl"):
                missing.append(f"{prefix}（{str(item.get('why') or '没拿到下载链接')[:40]}）")
                continue
            try:
                saved.append(flywheel.save_export_file(
                    row["shop_id"], day, prefix,
                    item.get("fileName") or f"{prefix}.xlsx", fetch(item["fileUrl"])))
            except Exception as error:  # noqa: BLE001 - 单张失败不拖累其它
                failed.append(f"{prefix}：{str(error)[:60]}")
        try:
            merged = flywheel.merge_export_dir(row["shop_id"], day)
        except Exception as error:  # noqa: BLE001 - 合并失败也要给终态
            merged = {}
            failed.append(f"合并：{str(error)[:80]}")
        notes = []
        if merged.get("skipped"):
            notes.append("跳过空表 " + "；".join(
                str(item).split(".xlsx")[0][:12] for item in merged["skipped"]))
        if missing:
            notes.append("没拿到文件 " + "；".join(missing))
        if failed:
            notes.append("失败 " + "；".join(failed))
        tail = ("｜" + "｜".join(notes)) if notes else ""
        if merged and merged.get("kept_existing"):
            # 缺「全量」那张：不覆盖当天已有快照，让运营重导一次
            ok = False
            detail = (f"只导到 {len(saved)} 张表（缺「全量」），合并只有 {merged['rows']} 个商品；"
                      f"当天快照保留原样，请重新导出{tail}")
        elif merged:
            detail = (f"导出 {len(saved)} 张表 → 读到 {merged['rows']} 个商品、"
                      f"{merged['slots']} 个坑位{tail}")
            ok = True
        else:
            ok = False
            detail = (f"导出表下载了 {len(saved)} 张，但合并不出商品{tail}")
    receipt = {"state": "ok" if ok else "failed", "message": detail}
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if ok else "failed", json.dumps(receipt, ensure_ascii=False),
                        db.now(), row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "图文飞轮 · 导出数据",
           "成功" if ok else "失败", detail=detail[:300])
    return ok, detail[:200]


def finish_flywheel_categories(connection, row, result):
    payload = json.loads(row["payload"])
    facts = result.get("facts") or {}
    ok = result.get("state") == "ok"
    detail = str(result.get("message") or "")
    if str(row.get("status") or "") == "cancelled":
        # 任务已被取消（例如整表翻页触发平台风控，2026-12-21）：迟到的回执不许再写快照
        detail = "分类读取任务已取消，回执不再落盘"
        connection.execute("UPDATE rpa_queue SET result=?, updated_at=? WHERE rpa_id=?",
                           (json.dumps({"state": "cancelled", "message": detail}, ensure_ascii=False),
                            db.now(), row["rpa_id"]))
        try:
            flywheel.record_category_pull(row["shop_id"], str(payload.get("day") or ""), False, detail)
        except (ValueError, OSError):
            pass
        return False, detail
    if ok:
        try:
            if str(facts["platform_shop_id"]) != str(payload["platform_shop_id"]):
                raise ValueError("素材中心登录的店铺与飞轮店铺不一致")
            if set(facts["categories"]) != set(flywheel.flywheel_inputs.MATERIAL_CATEGORIES):
                raise ValueError("未读完全部商品分类")
            written = flywheel.write_categories(row["shop_id"], payload["day"], facts["rows"])
            detail = f"读到 {written} 个带标签的商品"
        except (KeyError, TypeError, ValueError, OSError) as error:
            ok, detail = False, f"分类快照未保存：{error}"
    receipt = {"state": "ok" if ok else "failed", "message": detail, "counts": facts.get("counts")}
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if ok else "failed", json.dumps(receipt, ensure_ascii=False), db.now(), row["rpa_id"]))
    # 2026-12-22：失败也要记一笔——不然失败不留快照文件，冷却就不生效，能立刻再点一次「拉素材分类」
    try:
        flywheel.record_category_pull(row["shop_id"], str(payload.get("day") or ""), ok, detail)
    except (ValueError, OSError):
        pass
    return ok, detail[:200]


def enqueue_soutui_record(connection, shop_id, seconds=90):
    """搜推素材：录制平台接口（运营手工走一遍发布，扩展抓 mtop/api 调用）。"""
    payload = {"module": "content", "shop_id": shop_id, "seconds": int(seconds),
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_record', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "搜推素材 · 接口录制", "排队",
           detail=f"{seconds} 秒内记录平台接口调用")
    return rpa_id


def enqueue_soutui_publish(connection, shop_id, product_id, video_path="", confirm=False):
    """搜推素材位：在素材中心「搜推素材」里给某商品发布素材（默认只诊断，confirm 才点确定）。"""
    payload = {"module": "content", "shop_id": shop_id, "product_id": str(product_id),
               "video_path": str(video_path or ""), "confirm": bool(confirm),
               "url": "https://myseller.taobao.com/home.htm/material-center"
                      "/material-management?tab=recommend"}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'soutui_publish', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "搜推素材 · 发布", "排队",
           detail=f"商品 {product_id}｜{'带视频' if video_path else '仅诊断'}"
                  f"｜{'提交' if confirm else '不提交'}")
    return rpa_id


def finish_soutui_publish(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state in ("ok", "needs_review") else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "搜推素材 · 发布",
           "成功" if state == "ok" else ("需人工核对" if state == "needs_review" else "失败"),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_space_verify(connection, shop_id, keyword, expect=4):
    """买家秀：只读回查图片空间里某关键词有没有 N 张（不上传、不扣点）。"""
    payload = {"module": "content", "shop_id": shop_id, "keyword": str(keyword),
               "urls": ["x"] * int(expect), "names": [], "verify_only": True}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_space_upload', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 重新核对上传", "排队", detail=str(keyword))
    return rpa_id


def finish_buyershow_space_upload(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    if state == "ok" and facts.get("keyword"):
        # 只读回查成功 → 把等着的篇翻成 space_ready（之前误判上传失败的就能救回来）
        connection.execute(
            "UPDATE buyershow_posts SET publish='space_ready', space_state='verified', error='',"
            " updated_at=? WHERE space_keyword=? AND publish IN ('uploading','upload_failed')",
            (db.now(), str(facts["keyword"])))
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(),
                        row["rpa_id"]))
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 图片空间上传",
           {"ok": "成功", "needs_review": "待核对"}.get(state, "失败"),
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_buyershow_token(connection, shop_id, origin=""):
    """买家秀：让执行端把平台 token 读回来（一次性，几秒完成）。"""
    payload = {"module": "content", "shop_id": shop_id, "origin": str(origin or "")}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'buyershow_token', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "买家秀 · 读取平台 token", "排队", detail=origin or "默认 origin")
    return rpa_id


def finish_buyershow_token(connection, row, result):
    """成功就把 token 与额度写进 settings，后面生图直接复用。"""
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state == "ok" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:12000], db.now(),
                        row["rpa_id"]))
    if state == "ok" and facts.get("token"):
        me = facts.get("me") or {}
        for key, value in {
            "buyershow_token": str(facts["token"]),
            "buyershow_origin": str(facts.get("origin") or ""),
            "buyershow_unit_points": int(me.get("unit_points") or 4),
            "buyershow_balance": int(me.get("balance") or 0),
            "buyershow_token_at": db.now(),
        }.items():
            db.set_setting(connection, key, value)
    db.log(connection, row["shop_id"], "rpa", "买家秀 · 读取平台 token",
           "成功" if state == "ok" else "失败",
           error_type=str((result or {}).get("error_type") or ""),
           detail=str((result or {}).get("message") or "")[:300])
    return state == "ok", str((result or {}).get("message") or "")[:200]


def enqueue_materials_cleanup(connection, shop_id, prefix, keep=(), dry_run=False, max_delete=10):
    """素材库清理：删掉文件名里带 prefix 的多余副本，keep 里的那几条保留。"""
    payload = {"module": "content", "shop_id": shop_id, "prefix": str(prefix),
               "keep": [str(name) for name in (keep or [])], "dry_run": bool(dry_run),
               "max_delete": int(max_delete)}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'materials_cleanup', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "素材库清理", "排队",
           detail=f"前缀 {prefix}｜保留 {', '.join(payload['keep']) or '无'}"
                  f"{'（只预检）' if dry_run else ''}")
    return rpa_id


def finish_materials_cleanup(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:40000], db.now(), row["rpa_id"]))
    message = str((result or {}).get("message") or "")
    deleted = len(facts.get("deleted") or [])
    db.log(connection, row["shop_id"], "rpa", "素材库清理",
           "成功" if state != "failed" else "失败",
           error_type=str((result or {}).get("error_type") or ""),
           detail=(f"删除 {deleted} 条；" if deleted else "") + message[:300])
    return state != "failed", message[:220]


def finish_collect_product(connection, row, result):
    """采集回执：采到主图就把任务放回队列重排，没采到就记录原因留在人工补充队列。"""
    state = str((result or {}).get("state") or "failed")
    facts = (result or {}).get("facts") or {}
    payload = json.loads(row["payload"] or "{}")
    task_id = payload.get("task_id") or row["task_id"] or ""
    message = str((result or {}).get("message") or "")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result), ensure_ascii=False)[:12000], db.now(), row["rpa_id"]))
    mains = int(facts.get("main_count") or 0)
    details = int(facts.get("detail_count") or 0)
    ok = state != "failed" and mains > 0
    if ok and task_id:
        task = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is not None and task["status"] in ("needs_attention", "failed", "unknown"):
            transition(connection, task, "pending",
                       note=f"已采集素材：主图 {mains} 张 / 详情图 {details} 张，重新排队")
    db.log(connection, row["shop_id"], "rpa", "采集商品素材 · 内容源",
           "成功" if ok else "失败", task_id=task_id,
           error_type="" if ok else "materials_missing",
           detail=f"主图 {mains} 张 / 详情图 {details} 张；{message}"[:400])
    return True, (f"采集完成：主图 {mains} 张 / 详情图 {details} 张" if ok
                  else f"采集未取到主图：{message[:160]}")


def finish_content_publish(connection, row, result):
    """回写：自检只记日志；真发布成功则把任务标为已发布并留回执。"""
    state = str((result or {}).get("state") or "failed")
    payload = json.loads(row["payload"] or "{}")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state in ("submitted", "needs_review") else "failed",
                        json.dumps(_trim_result(result, limit=10), ensure_ascii=False)[:20000],
                        db.now(), row["rpa_id"]))
    facts = (result or {}).get("facts") or {}
    message = str((result or {}).get("message") or "")
    task_id = payload.get("task_id") or ""
    submitted = bool(facts.get("submitted"))
    work_id = str(facts.get("work_id") or "").strip()
    connection.execute("UPDATE tasks SET notes=?, updated_at=? WHERE id=?", (message[:400], db.now(), task_id))
    # 买家秀：光合真发成功 → 这一篇直接翻成「已发布」，回执留在 error 之外的字段里
    buyershow_ref = payload.get("buyershow") or {}
    if buyershow_ref.get("run_id") and payload.get("do_submit"):
        if submitted:
            connection.execute(
                "UPDATE buyershow_posts SET publish='published', space_state='guanghe_ok', error=?,"
                " guanghe_work_id=?, guanghe_work_status=?, guanghe_checked_at=?,"
                " updated_at=? WHERE run_id=? AND product_id=? AND idx=?",
                ((f"光合作品 {work_id}" if work_id else message[:80]),
                 work_id, "已提交审核" if work_id else "未核对", db.now(), db.now(),
                 buyershow_ref["run_id"], str(buyershow_ref.get("product_id") or ""),
                 int(buyershow_ref.get("idx") or 0)))
            db.log(connection, row["shop_id"], "rpa", "买家秀 · 光合已发布", "已发布",
                   detail=f"{buyershow_ref.get('product_id')} 第 {buyershow_ref.get('idx')} 篇"
                          f"｜作品 {work_id or '-'}")
        else:
            # 失败要把「光合发布中」退回去，否则这一篇会被锁死、页面上也勾不动
            connection.execute(
                "UPDATE buyershow_posts SET publish='pending', error=?, updated_at=?"
                " WHERE run_id=? AND product_id=? AND idx=? AND publish='guanghe_publishing'",
                (message[:180] or "光合发布失败", db.now(), buyershow_ref["run_id"],
                 str(buyershow_ref.get("product_id") or ""), int(buyershow_ref.get("idx") or 0)))
    if payload.get("do_submit") and submitted:
        receipt = f"光合作品 {work_id}" if work_id else message[:200]
        connection.execute(
            "UPDATE tasks SET status='published', receipt=?, published_at=?, updated_at=? WHERE id=?",
            (receipt[:200], db.now(), db.now(), task_id))
    # 2026-12-19：视频仓库 / 视频飞轮「本地导入」的视频，光合结果也要回写 ——
    # 原来这里只回写买家秀篇，那批视频的坑位状态和飞轮记录一直停在「已排队」。
    if payload.get("do_submit"):
        published = submitted or state in ("submitted", "published")
        receipt_text = (f"光合作品 {work_id}" if work_id
                        else (message[:120] or ("已提交" if published else "发布失败")))
        for target in connection.execute(
                "SELECT video_id FROM video_targets WHERE target='guanghe' AND rpa_id=?",
                (row["rpa_id"],)).fetchall():
            connection.execute(
                "UPDATE video_targets SET status=?, message=?, work_id=?, published_at=?, updated_at=?"
                " WHERE video_id=? AND target='guanghe'",
                ("published" if published else "failed", receipt_text[:300],
                 work_id if published else "", db.now() if published else "", db.now(),
                 target["video_id"]))
            video_flywheel.mark_published(connection, target["video_id"], published, receipt_text)
    db.log(connection, row["shop_id"], "rpa",
           "光合发布" if payload.get("do_submit") else "光合自检填充",
           "已发布" if (payload.get("do_submit") and submitted) else ("需人工核对" if state != "failed" else "失败"),
           task_id=task_id, error_type=str((result or {}).get("error_type") or ""),
           detail=(f"作品 {work_id}；" if work_id else "") + message[:380])
    # 主图视频是两段式：先把成片传进素材库，再回素材中心挂到商品视频位。
    # 第一段（channel=basic 上传）成功后自动排队第二段，运营不需要再点。
    chain = payload.get("chain_attach") or {}
    if chain.get("product_id") and state in ("submitted", "published", "ok"):
        product_id = str(chain["product_id"])
        video_path = str(chain.get("video_path") or payload.get("video_path") or "")
        attach_id = enqueue_attach_basic_video(
            connection, row["shop_id"], product_id, video_path, task_id=task_id,
            video_name=str(chain.get("video_name") or ""))
        db.log(connection, row["shop_id"], "rpa", "主图视频 · 第二段（挂商品位）", "排队",
               task_id=task_id, detail=f"商品 {product_id}｜素材 {chain.get('video_name') or ''}")
        if task_id:
            connection.execute("UPDATE tasks SET notes=?, updated_at=? WHERE id=?",
                               (f"成片已进素材库，正在提交到商品视频位（{attach_id[:8]}）"[:400],
                                db.now(), task_id))
    return True, message[:220]


def enqueue_content_probe(connection, shop_id, url="", enter_editor=True, debug_entry=False, image_path="",
                          form="image", probe_click=""):
    """光合发布页取证：先进入「发布作品」编辑器，再只读导出控件结构。"""
    payload = {"module": "content", "shop_id": shop_id,
               "url": url or "https://creator.guanghe.taobao.com/",
               "enter_editor": bool(enter_editor), "form": "video" if form == "video" else "image"}
    if debug_entry:
        payload["debug_entry"] = True
    if image_path:
        payload["image_path"] = str(image_path)
    if probe_click:
        payload["probe_click"] = str(probe_click)
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'content_probe', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "发布页取证 · 内容中心", "排队", detail=payload["url"][:160])
    return rpa_id


def finish_content_probe(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=10), ensure_ascii=False)[:30000],
                        db.now(), row["rpa_id"]))
    shots = Path(__file__).resolve().parent.parent / "data" / "_shots"
    shots.mkdir(parents=True, exist_ok=True)
    stamp = db.now().replace(":", "").replace("+", "_")
    path = shots / f"content-probe-{stamp}.json"
    try:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        saved = str(path)
    except OSError as error:
        saved = f"写文件失败：{error}"
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "发布页取证 · 内容中心",
           "成功" if state != "failed" else "失败", detail=f"{message}；记录：{saved}"[:400])
    return True, f"发布页取证完成：{message}；已保存到 {saved}"


def enqueue_api_status(connection, shop_id, opportunity_ids):
    """回查平台审核状态：把已提报商机的报告状态与平台额度同步回中台。"""
    payload = {"module": "opportunity", "shop_id": shop_id,
               "opportunity_ids": [str(value) for value in opportunity_ids][:30]}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_status', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "回查审核状态 · 商机发现", "排队",
           detail=f"{len(payload['opportunity_ids'])} 个商机")
    return rpa_id


def finish_api_status(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=40), ensure_ascii=False)[:20000],
                        db.now(), row["rpa_id"]))
    facts = (result or {}).get("facts") or {}
    updated = submissions.apply_platform_status(connection, row["shop_id"], "opportunity", facts)
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "回查审核状态 · 商机发现",
           "成功" if state != "failed" else "失败", detail=f"更新 {updated} 条。{message}"[:400])
    return True, f"审核状态已同步：更新 {updated} 个商机。{message}"[:220]


API_DISCOVER_MAX_TRENDS = 200
API_DISCOVER_MAX_PAGES = 10


def enqueue_api_discover(connection, shop_id, max_cards=API_DISCOVER_MAX_TRENDS,
                         read_products=True, pages=API_DISCOVER_MAX_PAGES):
    """接口版读取：让扩展调平台接口拿商机列表 + 可提报商品（后台直连，不点 DOM）。

    2026-12-29 运营：「可提报数量太少，但不想牺牲精确性，把读趋势放开」。
    匹配口径（opp_precision ≥80）不动，只把一次读取从 3 页 60 个趋势放大到
    10 页 200 个趋势（扩展 listOpportunities 每页 20 个）。
    """
    payload = {"module": "opportunity", "shop_id": shop_id,
               "max_cards": max(1, min(API_DISCOVER_MAX_TRENDS, int(max_cards))),
               "read_products": bool(read_products),
               "pages": max(1, min(API_DISCOVER_MAX_PAGES, int(pages)))}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_discover', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "接口读取清单 · 商机发现", "排队",
           detail=f"最多 {payload['max_cards']} 个商机（列表翻 {payload['pages']} 页），"
                  f"{'含商品明细' if read_products else '只读列表'}")
    return rpa_id


def enqueue_api_probe(connection, shop_id):
    """接口侦察：重载页面并点「搜索」，记录平台接口清单 + 检查 mtop SDK 可用性。"""
    payload = {"module": "opportunity", "shop_id": shop_id}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_api_probe', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "接口侦察 · 商机发现", "排队", detail="重载页面 + 点搜索，记录 mtop 接口")
    return rpa_id


def finish_api_probe(connection, row, result):
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=50), ensure_ascii=False)[:30000],
                        db.now(), row["rpa_id"]))
    shots = Path(__file__).resolve().parent.parent / "data" / "_shots"
    shots.mkdir(parents=True, exist_ok=True)
    stamp = db.now().replace(":", "").replace("+", "_")
    path = shots / f"api-probe-{stamp}.json"
    try:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        saved = str(path)
    except OSError as error:
        saved = f"写文件失败：{error}"
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "接口侦察 · 商机发现",
           "成功" if state != "failed" else "失败", detail=f"{message}；记录：{saved}"[:400])
    return True, f"接口侦察完成：{message}；记录已保存到 {saved}"


def enqueue_record_submit(connection, shop_id, seconds=90):
    """录制模式：不点击，只记录运营手工提报期间的平台接口（用来拿到真正的提报 API）。"""
    payload = {"module": "opportunity", "shop_id": shop_id, "seconds": max(20, min(180, int(seconds)))}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_record', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "录制提报接口 · 商机发现", "排队",
           detail=f"{payload['seconds']} 秒内记录平台接口调用")
    return rpa_id


def finish_record_submit(connection, row, result):
    """录制结果落盘 + 写日志，方便照着接口实现直连提报。"""
    payload = json.loads(row["payload"] or "{}")
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=50), ensure_ascii=False)[:30000],
                        db.now(), row["rpa_id"]))
    shots = Path(__file__).resolve().parent.parent / "data" / "_shots"
    shots.mkdir(parents=True, exist_ok=True)
    stamp = db.now().replace(":", "").replace("+", "_")
    path = shots / f"submit-record-{stamp}.json"
    try:
        path.write_text(json.dumps({"payload": payload, "result": result}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        saved = str(path)
    except OSError as error:
        saved = f"写文件失败：{error}"
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "录制提报接口 · 商机发现",
           "成功" if state != "failed" else "失败", detail=f"{message}；记录文件：{saved}"[:400])
    return True, f"录制完成：{message}；记录已保存到 {saved}"


def enqueue_probe_submit(connection, shop_id, target_key=""):
    """页面取证：让扩展点一次「提报」，把前后 DOM/iframe/新标签页证据抓回来写成 JSON 文件。"""
    payload = {"module": "opportunity", "shop_id": shop_id, "target_key": target_key, "wait_ms": 3000}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'opportunity_probe', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", "页面取证 · 商机发现", "排队",
           detail=f"目标商机：{target_key or '第一张卡片'}")
    return rpa_id


def finish_probe_submit(connection, row, result):
    """把取证结果落到 data/_shots/panel-probe-*.json，同时写日志（排查用，不改业务数据）。"""
    payload = json.loads(row["payload"] or "{}")
    state = str((result or {}).get("state") or "failed")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state != "failed" else "failed",
                        json.dumps(_trim_result(result, limit=6), ensure_ascii=False)[:20000],
                        db.now(), row["rpa_id"]))
    shots = Path(__file__).resolve().parent.parent / "data" / "_shots"
    shots.mkdir(parents=True, exist_ok=True)
    stamp = db.now().replace(":", "").replace("+", "_")
    path = shots / f"panel-probe-{stamp}.json"
    try:
        path.write_text(json.dumps({"payload": payload, "result": result},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        saved = str(path)
    except OSError as error:
        saved = f"写文件失败：{error}"
    message = str((result or {}).get("message") or "")
    db.log(connection, row["shop_id"], "rpa", "页面取证 · 商机发现",
           "成功" if state != "failed" else "失败", detail=f"{message}；证据文件：{saved}"[:400])
    return True, f"页面取证完成：{message}；证据已保存到 {saved}"


def enqueue_probe(connection, shop_id, module, url, keywords):
    """准入检查的页面探测：交给浏览器扩展只读打开页面，把看到的事实回传写证据。"""
    payload = {"module": module, "shop_id": shop_id, "url": url, "keywords": keywords}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'probe_module', ?, 'queued', NULL, '', '{}', ?, ?)",
        (rpa_id, shop_id, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    db.log(connection, shop_id, "rpa", f"页面探测 · {const.MODULE_LABEL.get(module, module)}", "排队",
           detail=url[:200])
    return rpa_id


def finish_probe(connection, row, result):
    """写入探测结论：把扩展看到的页面事实落到准入证据，结论不自动判「通过」。"""
    payload = json.loads(row["payload"] or "{}")
    module = payload.get("module") or "soutui"
    shop_id = row["shop_id"]
    if result and result.get("state") == "failed" and not result.get("facts"):
        connection.execute("UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
                           (json.dumps(result, ensure_ascii=False)[:4000], db.now(), row["rpa_id"]))
        db.log(connection, shop_id, "rpa", f"页面探测 · {const.MODULE_LABEL.get(module, module)}", "失败",
               error_type=str(result.get("error_type") or "locate_failed"),
               detail=str(result.get("message") or "")[:400])
        return False, str(result.get("message") or "页面探测失败")
    facts = (result or {}).get("facts") or {}
    hits = facts.get("keywordHits") or {}
    lines = [
        f"页面：{facts.get('title') or '—'}（{facts.get('url') or payload.get('url') or '—'}）",
        f"命中关键词：{'、'.join(f'{key}×{value}' for key, value in hits.items()) or '无'}",
        f"页面按钮：{'、'.join((facts.get('buttons') or [])[:8]) or '无'}",
        f"文件上传控件：{'有' if facts.get('fileInputs') else '无'}；表格行：{facts.get('tableRows', 0)}",
    ]
    evidence = "只读探测结果 → " + "；".join(lines)
    if result and result.get("state") == "challenge":
        evidence += "；页面出现安全验证，需人工处理后重探。"
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done", json.dumps(result, ensure_ascii=False)[:4000], db.now(), row["rpa_id"]))
    for item in (1, 3):
        row_existing = connection.execute(
            "SELECT evidence FROM readiness_checks WHERE shop_id=? AND module=? AND check_item=?",
            (shop_id, module, item)).fetchone()
        merged = (row_existing["evidence"] if row_existing else "") or ""
        merged = (merged + "\n" if merged else "") + evidence
        connection.execute(
            """INSERT INTO readiness_checks
            (shop_id, module, check_item, result, evidence, fallback_behavior, blocker_reason, owner,
             planned_resolve_date, checked_at)
            VALUES (?, ?, ?, '未验证', ?, '', '', '', '', ?)
            ON CONFLICT(shop_id, module, check_item) DO UPDATE SET
            evidence=excluded.evidence, checked_at=excluded.checked_at""",
            (shop_id, module, item, merged[-1500:], db.now()))
    db.log(connection, shop_id, "rpa", f"页面探测 · {const.MODULE_LABEL.get(module, module)}", "成功",
           detail=evidence[:400])
    db.alert(connection, "info", "probe_done",
             f"{const.MODULE_LABEL.get(module, module)} 页面探测完成，证据已写入第 1、3 项，请核对后给结论",
             shop_id=shop_id)
    return True, "探测完成，证据已写入第 1、3 项"


def _finish_main_video(connection, row, result):
    payload = json.loads(row["payload"] or "{}")
    review_attempt = payload.get("review_poll_attempt", 0)
    if (row["status"] not in ("queued", "claimed") or
            result.get("review_poll_attempt", 0) != review_attempt):
        return True, "该次执行回执已处理"

    state = str(result.get("state") or "failed")
    stamp = db.now()
    if state == "awaiting_review":
        result = dict(result)
        facts = result.get("facts")
        facts = facts if isinstance(facts, dict) else {}
        if (payload.get("inspect_only") or
                not (result.get("upload_ui_confirmed") is True or facts.get("upload_ui_confirmed") is True
                     or payload.get("resume_uploaded") is True)):
            state = "failed"
            result.update(state=state, message="未确认视频上传成功，无法安排审核回查")
        else:
            # 审核回查只用已上传的素材。即使浏览器关闭或进程重启，下一次领取时也不会重传。
            payload.update(resume_uploaded=True, skip_upload=True)
            for key, limit in (("upload_title", 80), ("upload_card_key", 400)):
                value = result.get(key) or facts.get(key)
                if isinstance(value, str) and value:
                    payload[key] = value[:limit]
            covers = result.get("upload_covers") or facts.get("upload_covers")
            if isinstance(covers, list) and covers:
                payload["upload_covers"] = [cover[:400] for cover in covers[:4] if isinstance(cover, str)]
            if not MAIN_VIDEO_AUTO_REVIEW_RETRY:
                # 关掉自动回查：停在「待挂载」，不排下一次、不开标签页。
                # 素材仍保留续传标记，2 小时内人工点发布不会重复上传。
                state = "pending_attach"
                result.update(state=state,
                             message="素材还在千牛审核，过审后重新点一次发布即可挂载")
                payload.pop("next_review_at", None)
            elif review_attempt < len(MAIN_VIDEO_REVIEW_DELAYS):
                due = datetime.fromisoformat(stamp) + timedelta(minutes=MAIN_VIDEO_REVIEW_DELAYS[review_attempt])
                payload.update(next_review_at=due.isoformat(timespec="seconds"),
                               review_poll_attempt=review_attempt + 1)
            else:
                state = "pending_attach"
                result.update(state=state, message="已结束定时回查，待千牛视频可选后可补挂")
                payload.pop("next_review_at", None)
                # 定时回查用尽后不要让续传标记继续粘着：素材库副本可能已被清理/改名，
                # 再按旧文件名找会永远找不到（2026-12-12 实测死循环），下次必须重传。
                for stale_key in ("resume_uploaded", "skip_upload", "upload_title",
                                  "upload_card_key", "upload_covers"):
                    payload.pop(stale_key, None)

    queue_status = {"awaiting_review": "waiting_review", "ok": "done",
                    "needs_human_pick": "done", "pending_attach": "done"}.get(state, "failed")
    message = str(result.get("message") or "")
    receipt = json.dumps(_trim_result(result), ensure_ascii=False)
    if len(receipt) > 60000:
        facts = result.get("facts")
        facts = facts if isinstance(facts, dict) else {}
        summary = {key: facts[key] for key in ("submitted", "slot_full", "already_attached_exact",
                   "already_attached", "slot", "upload_completed", "injected") if key in facts}
        receipt = json.dumps({"state": state, "message": message[:1500],
                              "error_type": result.get("error_type"), "facts": summary}, ensure_ascii=False)
    updated = connection.execute(
        "UPDATE rpa_queue SET status=?, result=?, payload=?, updated_at=?"
        " WHERE rpa_id=? AND status=? AND claimed_at IS ? AND payload=?",
        (queue_status, receipt, json.dumps(payload, ensure_ascii=False), stamp,
         row["rpa_id"], row["status"], row["claimed_at"], row["payload"])).rowcount
    if not updated:
        return True, "该次执行回执已处理"
    db.log(connection, row["shop_id"], "rpa", "主图视频 · 第二段（挂商品位）",
           {"ok": "成功", "needs_human_pick": "等人工点选", "needs_review": "待核对",
            "awaiting_review": "等待千牛审核", "review_rejected": "审核未通过",
            "pending_attach": "待挂载"}.get(state, "失败"),
           error_type=str(result.get("error_type") or ""), detail=message[:400])
    if state == "needs_human_pick":
        db.alert(connection, "warning", "attach_waiting_human",
                 f"商品 {payload.get('product_id', '')} 的主图视频已列在弹层里，"
                 f"请在浏览器里点一下卡片缩略图，扩展会自动确认上传",
                 shop_id=row["shop_id"])
    return state in ("ok", "pending_attach", "awaiting_review", "review_rejected"), message[:220]


def finish_rpa(connection, rpa_id, result):
    row = connection.execute("SELECT rowid AS queue_seq, * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    if row is None:
        return False, "找不到该 RPA 任务"
    if row["action"] == "probe_module":
        return finish_probe(connection, dict(row), result)
    if row["action"] == "opportunity_probe":
        return finish_probe_submit(connection, dict(row), result)
    if row["action"] == "opportunity_record":
        return finish_record_submit(connection, dict(row), result)
    if row["action"] == "opportunity_api_probe":
        return finish_api_probe(connection, dict(row), result)
    if row["action"] == "opportunity_api_explore":
        return finish_api_explore(connection, dict(row), result)
    if row["action"] == "opportunity_api_status":
        return finish_api_status(connection, dict(row), result)
    if row["action"] == "content_probe":
        return finish_content_probe(connection, dict(row), result)
    if row["action"] == "content_publish":
        return finish_content_publish(connection, dict(row), result)
    if row["action"] == "collect_product":
        return finish_collect_product(connection, dict(row), result)
    if row["action"] == "buyershow_page_diag":
        return finish_buyershow_page_diag(connection, dict(row), result)
    if row["action"] == "buyershow_publish":
        return finish_buyershow_publish(connection, dict(row), result)
    if row["action"] == "buyershow_space_upload":
        return finish_buyershow_space_upload(connection, dict(row), result)
    if row["action"] == "buyershow_token":
        return finish_buyershow_token(connection, dict(row), result)
    if row["action"] == "gemini_video":
        return finish_gemini_video(connection, dict(row), result)
    if row["action"] == "soutui_publish":
        return finish_soutui_publish(connection, dict(row), result)
    if row["action"] == "flywheel_slots":
        return finish_flywheel_slots(connection, dict(row), result)
    if row["action"] == "flywheel_categories":
        return finish_flywheel_categories(connection, dict(row), result)
    if row["action"] == "flywheel_export":
        return finish_flywheel_export(connection, dict(row), result)
    if row["action"] == "page_mtop":
        return finish_page_mtop(connection, dict(row), result)
    if row["action"] == "flywheel_cate_probe":
        # 诊断：素材中心点一下分类勾选框，把页面自己发的请求抓回来（整表翻页会触发风控）
        state = str((result or {}).get("state") or "failed")
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if state == "ok" else "failed",
                            json.dumps(_trim_result(result), ensure_ascii=False)[:120000], db.now(),
                            row["rpa_id"]))
        message = str((result or {}).get("message") or "")
        db.log(connection, row["shop_id"], "rpa", "分类筛选抓包",
               "成功" if state == "ok" else "失败", detail=message[:300])
        return state == "ok", message[:200]
    if row["action"] == "soutui_delete":
        return finish_soutui_delete(connection, dict(row), result)
    if row["action"] in ("soutui_video", "soutui_image", "soutui_slots"):
        return finish_soutui_video(connection, dict(row), result)
    if row["action"] == "materials_cleanup":
        return finish_materials_cleanup(connection, dict(row), result)
    if row["action"] == "attach_basic_video":
        return _finish_main_video(connection, row, result or {})
    if row["action"] == "probe_links":
        state = str((result or {}).get("state") or "failed")
        # 探针回执要能装下表格行/控件坐标，给到 120KB（截断会长出半截 JSON，读不出来）
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if state != "failed" else "failed",
                            json.dumps(_trim_result(result), ensure_ascii=False)[:120000], db.now(), row["rpa_id"]))
        db.log(connection, row["shop_id"], "rpa", "页面结构探针",
               "成功" if state != "failed" else "失败",
               detail=str((result or {}).get("message") or "")[:380])
        return True, str((result or {}).get("message") or "页面探针完成")[:220]
    if row["action"] == "opportunity_analyze":
        payload = json.loads(row["payload"] or "{}")
        state = str((result or {}).get("state") or "failed")
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if state != "failed" else "failed",
                            json.dumps(_trim_result(result), ensure_ascii=False)[:12000], db.now(), rpa_id))
        if state != "ok" or not payload.get("batch_id"):
            return True, "匹配未成功或批次信息缺失，未更新商品。"
        matched_trends, total, missing = submissions.apply_matches(
            connection, row["shop_id"], payload.get("module") or "opportunity",
            (result or {}).get("facts") or {}, batch_id=payload["batch_id"])
        message = str((result or {}).get("message") or "")
        db.log(connection, row["shop_id"], "rpa", "匹配候选商品", "成功" if state != "failed" else "失败",
               detail=f"{matched_trends} 个商机有可提报商品，共 {total} 件；{missing} 个没读到。{message}"[:400])
        hint = ""
        if not matched_trends and missing:
            hint = "（都没读到商品：多半是候选与页面当前内容不一致，点「读取清单」按当前页面重建候选后再匹配）"
        return True, f"匹配完成：{matched_trends} 个商机有可提报商品，共 {total} 件。{message}{hint}"[:300]
    if row["action"] == "newproduct_bulk_enroll":
        payload = json.loads(row["payload"] or "{}")
        state = str((result or {}).get("state") or "failed")
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if state in ("submitted", "needs_review") else "failed",
                            json.dumps(result, ensure_ascii=False)[:4000], db.now(), rpa_id))
        status = {"submitted": "submitted", "needs_review": "needs_review"}.get(state, "failed")
        message = str((result or {}).get("message") or "")[:400]
        error_type = str((result or {}).get("error_type") or "")
        ids = payload.get("submission_ids") or []
        for submission_id in ids:
            connection.execute(
                "UPDATE submissions SET status=?, detail=?, updated_at=? WHERE submission_id=?",
                (status, json.dumps({"message": message, "error_type": error_type}, ensure_ascii=False)[:2000],
                 db.now(), submission_id))
        db.log(connection, row["shop_id"], "rpa", f"批量报名 {len(ids)} 条",
               submissions.STATUS_LABEL.get(status, status), error_type=error_type, detail=message)
        if status != "submitted":
            db.alert(connection, "warning", "submission_failed",
                     f"批量报名未完成（{len(ids)} 条）：{message or error_type}", shop_id=row["shop_id"])
        return True, f"批量报名 {len(ids)} 条 → {submissions.STATUS_LABEL.get(status, status)}"
    if row["action"] in ("opportunity_submit", "opportunity_api_submit", "newproduct_enroll"):
        payload = json.loads(row["payload"] or "{}")
        state = str((result or {}).get("state") or "failed")
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if state in ("submitted", "needs_review") else "failed",
                            json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(), rpa_id))
        submissions.record_platform_quota(connection, (result or {}).get("facts") or {})
        ok, message = submissions.finish_submission(connection, payload, result)
        return ok, message
    if row["action"] in ("opportunity_discover", "newproduct_discover", "opportunity_api_discover"):
        module = "opportunity" if row["action"] != "newproduct_discover" else "newproduct"
        rows = ((result or {}).get("facts") or {}).get("items")
        ok = (result or {}).get("state") == "ok" and isinstance(rows, list)
        # 读清单回执里带平台最新额度；之前只用于提示、没落设置，导致自动提报可能拿旧额度。
        if module == "opportunity":
            submissions.record_platform_quota(connection, (result or {}).get("facts") or {})
        # 存摘要，避免截断大清单后 result 变成非法 JSON。商品明细在 submissions。
        facts_summary = {"count": len(rows) if ok else 0}
        for key in ("occurrences", "unique_items"):
            value = ((result or {}).get("facts") or {}).get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                facts_summary[key] = value
        summary = {**(result or {}), "facts": facts_summary}
        changed = connection.execute(
            "UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=? AND status IN ('queued','claimed')",
            ("done" if ok else "failed", json.dumps(summary, ensure_ascii=False), db.now(), rpa_id)).rowcount
        if not changed:
            return True, "已处理或已取消的读取任务"
        message = str((result or {}).get("message") or "")
        if not ok:
            db.log(connection, row["shop_id"], "rpa", "读取清单", "失败", detail=message[:400])
            return True, "读取失败，未更新清单。" + message[:180]
        batch_id = f"{row['created_at']}#{row['queue_seq']:012d}"
        added, updated = submissions.upsert_candidates(connection, row["shop_id"], module, rows,
                                                       batch_id=batch_id)
        matched_trends, matched_items, missing = submissions.apply_panel_items(
            connection, row["shop_id"], module, rows, batch_id=batch_id)
        detail = f"新增 {added} 条，已知 {updated} 条。{message}"
        if matched_trends or missing:
            detail += f" 面板配对：{matched_trends} 个商机共 {matched_items} 件商品，{missing} 个没有商品。"
        db.log(connection, row["shop_id"], "rpa", f"读取清单 · {const.MODULE_LABEL.get(module, module)}",
               "成功", detail=detail[:400])
        return True, (f"读取完成：新增 {added} 条候选，已知 {updated} 条"
                      + (f"，{matched_trends} 个商机读到 {matched_items} 件可提报商品" if matched_trends else "")
                      + f"。{message}")[:220]
    if row["action"] == "guanghe_work_delete":
        from . import videos as videos_module

        state = str((result or {}).get("state") or "failed")
        connection.execute(
            "UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
            ("done" if state == "ok" else "failed",
             json.dumps(_trim_result(result), ensure_ascii=False)[:60000], db.now(), rpa_id))
        summary = videos_module.apply_guanghe_delete_results(connection, result)
        message = str((result or {}).get("message") or "删除任务已结束")
        db.log(connection, row["shop_id"], "rpa", "视频仓库 · 删除审核不通过光合",
               "成功" if state == "ok" else "失败",
               detail=(f"删除 {summary['deleted']} 条｜平台已无 {summary['missing']} 条"
                       f"｜跳过 {summary['skipped']} 条"
                       f"｜失败 {summary['failed']} 条｜{message}")[:400])
        return state == "ok", message[:220]
    item = dict(row)
    payload = json.loads(item["payload"] or "{}")
    # 主图视频第一段（传素材库）可能没有任务号：不能走「找不到对应任务」那条路，
    # 否则队列行永远停在 claimed，第二段也不会被排上。
    if not str(item["task_id"] or "").strip():
        state = str((result or {}).get("state") or "failed")
        # 只有真传进素材库才算成（3.68.2：needs_review 以前也被判成 done，
        # 于是「DOM 塞视频失败」的第一段照样排了第二段，账面上还是成功，纯假成功）
        ok = state in ("ok", "submitted", "published")
        connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                           ("done" if ok else "failed",
                            json.dumps(_trim_result(result), ensure_ascii=False)[:20000], db.now(), rpa_id))
        message = str((result or {}).get("message") or "")[:400]
        db.log(connection, item["shop_id"], "rpa", "主图视频 · 第一段（进素材库）",
               "成功" if ok else "失败", error_type=str((result or {}).get("error_type") or ""),
               detail=message)
        chain = payload.get("chain_attach") or {}
        if chain.get("product_id") and ok:
            attach_id = enqueue_attach_basic_video(
                connection, item["shop_id"], str(chain["product_id"]),
                str(chain.get("video_path") or payload.get("video_path") or ""),
                video_name=str(chain.get("video_name") or ""))
            db.log(connection, item["shop_id"], "rpa", "主图视频 · 第二段（挂商品位）", "排队",
                   detail=f"商品 {chain['product_id']}｜素材 {chain.get('video_name') or ''}")
            return True, f"已上传素材库，开始挂商品位（{attach_id[:8]}）"
        return ok, message
    task = reload_task(connection, item["task_id"])
    if task is None:
        return False, "找不到对应任务"
    state = (result or {}).get("state")
    receipt = str((result or {}).get("receipt") or "")
    message = str((result or {}).get("message") or "")[:400]
    error_type = str((result or {}).get("error_type") or "")
    connection.execute("UPDATE rpa_queue SET status=?, result=?, updated_at=? WHERE rpa_id=?",
                       ("done" if state in ("submitted", "published") else "failed",
                        json.dumps(result, ensure_ascii=False)[:4000], db.now(), rpa_id))
    if state in ("submitted", "published"):
        status = "published" if state == "published" else "submitted"
        connection.execute("UPDATE publishes SET status=?, receipt=?, published_at=? WHERE task_id=? AND status='publishing'",
                           (status, receipt, db.now(), task["id"]))
        connection.execute("UPDATE tasks SET status=?, receipt=?, published_at=?, notes=?, updated_at=? WHERE id=?",
                           (status, receipt, db.now(), message or "浏览器已完成提交", db.now(), task["id"]))
        db.log(connection, task["shop_id"], "rpa", "发布提交",
               "已发布" if status == "published" else "已提交", task_id=task["id"], detail=receipt or message)
        # 主图视频两段式：千牛素材库传完（第一段）后自动挂到商品视频位（第二段）
        chain = payload.get("chain_attach") or {}
        if chain.get("product_id"):
            product_id = str(chain["product_id"])
            attach_id = enqueue_attach_basic_video(
                connection, task["shop_id"], product_id,
                str(chain.get("video_path") or payload.get("video_path") or ""),
                task_id=task["id"], video_name=str(chain.get("video_name") or ""))
            db.log(connection, task["shop_id"], "rpa", "主图视频 · 第二段（挂商品位）", "排队",
                   task_id=task["id"], detail=f"商品 {product_id}｜素材 {chain.get('video_name') or ''}")
            connection.execute("UPDATE tasks SET notes=?, updated_at=? WHERE id=?",
                               (f"成片已进素材库，正在提交到商品视频位（{attach_id[:8]}）"[:400],
                                db.now(), task["id"]))
        return True, message or "已提交"
    if state == "needs_review" or error_type == "captcha":
        channels.open_channel(connection, task["shop_id"], "rpa", message or "页面出现验证码")
    db.log(connection, task["shop_id"], "rpa", "发布提交", "失败", task_id=task["id"],
           error_type=error_type or "locate_failed", detail=message)
    ok, note = _publish_failure(connection, task, "rpa", message or "浏览器执行失败", error_type=error_type)
    return ok, note


# ------------------------------------------------------------------ 调度
def tick(connection):
    channels.refresh(connection)
    reap_stale(connection)
    # 剩余预算/挂起店铺检查
    guard_shops = {row["shop_id"] for row in connection.execute("SELECT shop_id FROM shop_guard WHERE suspended=1")}
    claimed = connection.execute(
        """UPDATE tasks SET status='fetching', updated_at=?
        WHERE id = (SELECT id FROM tasks WHERE status='pending' ORDER BY priority DESC, created_at LIMIT 1)
          AND status='pending' RETURNING *""",
        (db.now(),),
    ).fetchone()
    if claimed:
        task = dict(claimed)
        if task["shop_id"] in guard_shops:
            transition(connection, task, "circuit_open", note="店铺已挂起，任务等待人工介入", reason="shop_suspended")
        else:
            connection.execute("UPDATE tasks SET status='pending' WHERE id=?", (task["id"],))
            try:
                produce(connection, reload_task(connection, task["id"]))
            except Exception:
                LOGGER.error("任务 %s 生产异常\n%s", task["id"], traceback.format_exc())
                current = reload_task(connection, task["id"])
                if current and current["status"] not in const.TERMINAL:
                    connection.execute(
                        "UPDATE tasks SET status='needs_attention', notes=?, terminal_reason='generation_failed', "
                        "updated_at=? WHERE id=?", ("生产过程出现异常，已安全停止，请查看执行日志后重新排队。",
                                                    db.now(), task["id"]))
                    db.alert(connection, "warning", "production_error",
                             f"任务 {task['product_id']} 生产异常，已安全停止", shop_id=task["shop_id"], task_id=task["id"])
                    db.log(connection, task["shop_id"], "local", "生产任务", "安全停止", task_id=task["id"],
                           error_type="generation_failed")
            return True
    # 待发布任务（已请求发布的）自动推进
    publish_row = connection.execute(
        """SELECT * FROM tasks WHERE status='ready' AND publish_requested=1
        ORDER BY priority DESC, created_at LIMIT 1""").fetchone()
    if publish_row:
        request_publish(connection, dict(publish_row))
        return True
    # 已提交任务的回查
    from . import jimengflow

    if jimengflow.poll(connection):
        return True
    return False


def recover(connection):
    """服务重启后的安全恢复：中断状态回到可重入点，不重复提交。"""
    stamp = db.now()
    connection.execute(
        "UPDATE tasks SET status='publishing', updated_at=? WHERE status='publishing' AND publish_requested=1", (stamp,))
    connection.execute(
        "UPDATE tasks SET status='pending', notes='服务重启，重新排队生成', updated_at=? WHERE status IN ('fetching','generating')",
        (stamp,))
    connection.execute(
        "UPDATE rpa_queue SET status='queued', claimed_by='', claimed_at=NULL, updated_at=? WHERE status='claimed'", (stamp,))
    connection.execute(
        "UPDATE channel_states SET state='OPEN', reason='服务重启，试探中断，等待复核', updated_at=? WHERE state='HALF_OPEN'",
        (stamp,))


def reap_stale(connection):
    """看门狗：长时间没有进展的生成中任务转入待人工处理，避免卡死队列。"""
    limit = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(timespec="seconds")
    stale = connection.execute(
        "SELECT * FROM tasks WHERE status='generating' AND updated_at<? AND generator<>'jimeng'", (limit,)).fetchall()
    for row in stale:
        connection.execute(
            "UPDATE tasks SET status='needs_attention', notes=?, terminal_reason='timeout', updated_at=? WHERE id=?",
            ("生成长时间无进展，已安全停止，请查看执行日志后重新排队。", db.now(), row["id"]))
        db.alert(connection, "warning", "task_stale",
                 f"任务 {row['product_id']} 生成超时，已停止", shop_id=row["shop_id"], task_id=row["id"])
    return len(stale)


def worker(stop_event=None):
    # 启动即收尾：被上次重启打断的即梦篇直接判失败，别让它们干等 20 分钟超时
    try:
        with db.connect() as connection:
            buyershow.reset_orphan_jimeng(connection)
    except Exception:  # noqa: BLE001
        LOGGER.error("买家秀重启收尾异常\n%s", traceback.format_exc())
    while not (stop_event and stop_event.is_set()):
        try:
            with db.connect() as connection:
                busy = tick(connection)
                try:
                    # 买家秀流水线：轮询出图任务 / 补位建单；失败不影响 RPA 派单
                    busy = buyershow.tick(connection) or busy
                except Exception:  # noqa: BLE001
                    LOGGER.error("买家秀流水线异常\n%s", traceback.format_exc())
                try:
                    # 搜推自动处理：重新生图出完的篇自动重发
                    busy = buyershow.soutui_auto_tick(connection) or busy
                except Exception:  # noqa: BLE001
                    LOGGER.error("搜推自动重发异常\n%s", traceback.format_exc())
        except Exception:  # 单次故障不终止调度线程
            LOGGER.error("调度循环异常\n%s", traceback.format_exc())
            busy = False
        try:
            # 图文飞轮：读当天落地文件、按滚动 GMV 建批、逐篇排队提交搜推。
            # 它自己开连接并 BEGIN IMMEDIATE，放在上面的写事务提交之后再跑，免得抢锁。
            busy = flywheel.tick() or busy
        except Exception:  # noqa: BLE001
            LOGGER.error("图文飞轮异常\n%s", traceback.format_exc())
        try:
            # 视频飞轮：每天北京时间定点（默认 23:00）扫视频目录，按款号+7 日 GMV 匹配商品，自动发光合。
            busy = video_flywheel.tick() or busy
        except Exception:  # noqa: BLE001
            LOGGER.error("视频飞轮异常\n%s", traceback.format_exc())
        try:
            # 商机发现自动提报：每天到点自动读 200 个趋势，读完自动排「候选」商机。
            busy = opportunity_auto.tick() or busy
        except Exception:  # noqa: BLE001
            LOGGER.error("商机自动提报异常\n%s", traceback.format_exc())
        try:
            # 图文飞轮 GMV：从生意参谋「商品-整体」补最近几天的支付金额（2026-12-22 从接口里挪到这里）。
            # 放在调度循环里而不是页面请求里：读共享盘 + 写几千行要十几秒，放在 GET 里会把
            # 其它页面的请求一起拖慢（用户反馈「打开菜单加载好一会儿」）。文件没变时只做几次 stat。
            busy = _sync_sycm_gmv() or busy
        except Exception:  # noqa: BLE001
            LOGGER.error("生意参谋 GMV 同步异常\n%s", traceback.format_exc())
        WAKE.wait(0.4 if busy else 2.0)
        WAKE.clear()


_NEXT_SYCM_SYNC = [0.0]


def _sync_sycm_gmv():
    """调度循环里顺手补生意参谋 GMV（最多 5 分钟查一次；文件没变只做几次 stat）。"""
    from . import style_catalog

    if time.monotonic() < _NEXT_SYCM_SYNC[0]:
        return False
    _NEXT_SYCM_SYNC[0] = time.monotonic() + 300
    moved = False
    with db.connect() as connection:
        for row in connection.execute("SELECT shop_id FROM shops WHERE shop_id<>?", (const.DEFAULT_SHOP,)):
            try:
                result = style_catalog.sync_gmv(connection, row["shop_id"])
                if result.get("days"):
                    moved = True
            except (style_catalog.StyleCatalogError, OSError, ValueError):
                continue
    return moved


def wake():
    WAKE.set()
