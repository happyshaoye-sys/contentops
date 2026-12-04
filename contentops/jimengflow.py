"""即梦 CLI 图生视频通道：草稿核对 → 积分确认 → 提交 → 回查下载 → 查重预检。

本通道是「模型调用费」通道，用于产出售价更高、画面更自然的成片；
协议与安全约束沿用即梦画布 CLI 的公开命令（node create/quote/confirm/run/status）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import jimeng
import workflow as flow

from . import channels, const, db, dedupe, media, specs, variants

LOGGER = logging.getLogger("contentops.jimeng")
LOCK = threading.Lock()
VERIFIED = {}

PHASE_PREPARING = "preparing"
PHASE_QUOTED = "quoted"
PHASE_APPROVED = "approved"
PHASE_SUBMITTING = "submitting"
PHASE_PROCESSING = "processing"
PHASE_READY = "ready"
PHASE_FAILED = "failed"


class JimengFlowError(Exception):
    pass


# ------------------------------------------------------------------ 设置与验证
def settings(connection):
    return connection.execute("SELECT canvas_id, model_id FROM jimeng_settings WHERE singleton=1").fetchone()


def account_fingerprint():
    return hashlib.sha256(jimeng.authenticate().encode()).hexdigest()


def verified(connection, settings_row):
    """验证结果持久化：重启中台后不必重新点一次「验证连接」。

    只保存画布/模型标识与账号指纹哈希，不含任何凭据；真正提交前仍会复核当前即梦账号。
    """
    if not settings_row or not jimeng.executable().is_file():
        return None
    with LOCK:
        if VERIFIED.get("settings") == dict(settings_row):
            return dict(VERIFIED)
    saved = db.get_setting(connection, "jimeng_verified", None)
    if isinstance(saved, dict) and saved.get("account_hash"):
        if saved.get("canvas_id") == settings_row["canvas_id"] and saved.get("model_id") == settings_row["model_id"]:
            record = {
                "settings": dict(settings_row),
                "account_hash": saved["account_hash"],
                "canvas_url": saved.get("canvas_url", ""),
                "verified_at": saved.get("verified_at", ""),
            }
            with LOCK:
                VERIFIED.update(record)
            return record
    return None


def state(connection):
    row = settings(connection)
    installed = jimeng.executable().is_file()
    checked = verified(connection, row)
    if not installed:
        reason = "当前项目未安装即梦画布 CLI（tools/jimeng-canvas/bin/dreamina-canvas.exe）。"
    elif not row:
        reason = "请读取并保存即梦画布与图生视频模型。"
    elif not checked:
        reason = "请点「验证连接」核验即梦账号、画布编辑权限与模型首帧模式。"
    else:
        verified_at = str(checked.get("verified_at") or "")[:19].replace("T", " ")
        reason = f"即梦账号、画布和视频模型已验证{f'（{verified_at}）' if verified_at else ''}。"
    return {
        "installed": installed,
        "ready": checked is not None,
        "profile": "default",
        "canvas_id": row["canvas_id"] if row else "",
        "model_id": row["model_id"] if row else "",
        "canvas_url": VERIFIED.get("canvas_url", "") if checked else "",
        "reason": reason,
    }


def save_settings(connection, canvas_id, model_id):
    canvas, model = jimeng.spec_config(canvas_id, model_id)
    connection.execute(
        "INSERT INTO jimeng_settings VALUES (1, ?, ?) ON CONFLICT(singleton) DO UPDATE SET canvas_id=excluded.canvas_id, model_id=excluded.model_id",
        (canvas, model))
    with LOCK:
        VERIFIED.clear()
    connection.execute("DELETE FROM settings WHERE key='jimeng_verified'")
    return state(connection)


def verify(connection):
    """验证当前保存配置：账号、画布编辑权限、模型首帧模式。"""
    row = settings(connection)
    if row is None:
        raise JimengFlowError("请先保存即梦画布和视频模型。")
    account_hash = account_fingerprint()
    mode = jimeng.model_mode(row["model_id"])
    canvas_url = jimeng.check_canvas(row["canvas_id"])
    stamp = db.now()
    with LOCK:
        VERIFIED.update(settings=dict(row), account_hash=account_hash, canvas_url=canvas_url,
                        mode=mode, verified_at=stamp)
    db.set_setting(connection, "jimeng_verified", {
        "canvas_id": row["canvas_id"], "model_id": row["model_id"],
        "account_hash": account_hash, "canvas_url": canvas_url, "verified_at": stamp,
    })
    db.log(connection, const.DEFAULT_SHOP, "jimeng", "验证即梦连接", "成功",
           detail=f"画布 {row['canvas_id']} · 模型 {row['model_id']}")
    return state(connection)


def discover(channel="guanghe"):
    account = account_fingerprint()
    canvases, suggested_canvas = jimeng.available_canvases()
    if not canvases:
        raise JimengFlowError("当前即梦空间没有可编辑画布，请先在即梦创建画布。")
    ratio, resolution, seconds = "3:4", "1080P", 12
    models, suggested_model = jimeng.available_models(ratio, resolution, seconds)
    if account_fingerprint() != account:
        raise JimengFlowError("读取期间即梦账号已切换，请重新读取。")
    return {"canvases": canvases, "models": models, "suggested_canvas_id": suggested_canvas,
            "suggested_model_id": suggested_model}


# ------------------------------------------------------------------ 规格
def video_spec(connection, task):
    plan = specs.plan(connection, task["position_type"], ratio=task["ratio"] or None,
                      duration=task["duration_target"] or None)
    seconds = min(int(plan["duration"]), 12)
    resolution = "1080P" if min(plan["width"], plan["height"]) >= 1080 else "720P"
    return (plan["width"], plan["height"]), plan["ratio"], resolution, seconds, plan


def bind(connection, task):
    row = settings(connection)
    checked = verified(connection, row)
    if checked is None:
        raise JimengFlowError("请先验证即梦连接（画布与模型）。")
    existing = connection.execute("SELECT 1 FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()
    if not existing:
        jimeng.bind(connection, task["id"], row, checked)
    return connection.execute("SELECT * FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()


def _update(connection, task, phase, status, note, **fields):
    assignments = ", ".join(f"{key}=?" for key in fields)
    if assignments:
        connection.execute(f"UPDATE jimeng_jobs SET phase=?, {assignments} WHERE job_id=?",
                           (phase, *fields.values(), task["id"]))
    else:
        connection.execute("UPDATE jimeng_jobs SET phase=? WHERE job_id=?", (phase, task["id"]))
    task = connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
    from . import engine

    engine.transition(connection, dict(task), status, note=note, channel="jimeng")


# ------------------------------------------------------------------ 主流程
def prepare(connection, task, materials):
    """上传首帧 → 保存草稿 → 取报价，进入待确认积分。"""
    from . import engine

    try:
        row = bind(connection, task)
        (width, height), ratio, resolution, seconds, plan = video_spec(connection, task)
        mode = jimeng.model_mode(row["model_id"])
        jimeng.require_media(mode, ratio, resolution, seconds)
        arguments = jimeng.video_arguments(row, ratio, resolution, seconds)
        dry = jimeng.cli(*arguments, "--dry-run")
        if dry.get("dryRun") is not True or dry.get("sideEffects") != []:
            raise JimengFlowError("即梦命令本地预检未通过。")
        generation_id = uuid4().hex
        work = engine.output_dir(task["id"], generation_id)
        work.mkdir(parents=True, exist_ok=True)
        first = materials["mains"][0]
        frame = work / "first-frame.jpg"
        media.prepare_frame(first, frame, width, height, "contain")
        config = variants.allocate(engine.variant_index(connection, task), task["position_type"],
                                   salt=f"{task['product_id']}|{task['style_code']}")
        caption = task["caption"] or variants.caption_for(task["module"], materials["title"], task["position_type"], config)
        connection.execute(
            "UPDATE tasks SET variant_config=?, caption=?, ratio=?, duration_target=?, notes=? WHERE id=?",
            (json.dumps(config, ensure_ascii=False), caption, ratio, seconds,
             "正在上传首帧并保存即梦草稿。", task["id"]))
        connection.commit()
        _update(connection, task, PHASE_PREPARING, "generating", "正在上传首帧并保存即梦草稿。",
                work_asset=generation_id, product=json.dumps({
                    "title": materials["title"], "level": materials["level"],
                    "sources": [{key: value for key, value in source.items()} for source in materials["sources"]],
                }, ensure_ascii=False))
        response = jimeng.cli("resource", "upload", "--file", str(frame), "--type", "image",
                              "--project-id", row["canvas_id"], "--resource-id", row["resource_id"],
                              timeout=90, mutating=True)
        if (response.get("resourceId") != row["resource_id"]
                or response.get("sourceProjectId", row["canvas_id"]) != row["canvas_id"]):
            raise JimengFlowError("即梦素材上传回执与当前画布不匹配。")
        saved = jimeng.cli(*arguments, mutating=True)
        if (saved.get("node") or {}).get("nodeId") != row["node_id"]:
            raise JimengFlowError("即梦草稿回执与当前任务不匹配。")
        _quote(connection, task, width, height, seconds, caption)
    except (jimeng.JimengError, flow.WorkflowError, media.MediaError, JimengFlowError, ValueError) as error:
        LOGGER.warning("即梦准备失败 %s: %s", task["id"], error)
        _fail(connection, task, f"即梦准备未完成：{error}")


def _quote(connection, task, width, height, seconds, caption, note="首帧和参数已核对，等待确认积分上限。"):
    row = connection.execute("SELECT * FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()
    _, ratio, resolution, _ = video_spec(connection, task)[0:4]
    version, duration = jimeng.verify_video_draft(row, ratio, resolution, 12)
    quote = jimeng.quote(row)
    if quote[1] != version:
        raise JimengFlowError("画布草稿在核对期间有更新，请重新核对。")
    points, version, subject, label = quote
    _update(connection, task, PHASE_QUOTED, "credit_required", f"草稿 {duration} 秒。{note}",
            quote=points, draft_version=version, quote_subject=subject, subject_label=label,
            approved=None, quote_id=uuid4().hex)
    connection.execute(
        "UPDATE tasks SET notes=?, duration_target=?, updated_at=? WHERE id=?",
        (f"即梦报价 {points} 积分，草稿 {duration} 秒，确认后开始生成。", seconds, db.now(), task["id"]))
    connection.commit()


def approve(connection, task_id, points, quote_id):
    """人工确认积分上限，转入生成。"""
    from . import engine

    changed = connection.execute(
        """UPDATE jimeng_jobs SET phase='approved', approved=?
        WHERE job_id=? AND phase='quoted' AND quote=? AND quote_id=?
          AND EXISTS (SELECT 1 FROM tasks WHERE id=? AND status='credit_required')""",
        (points, task_id, points, quote_id, task_id)).rowcount
    if changed != 1:
        return False, "报价已变更或任务已受理，请刷新后核对。"
    connection.execute("UPDATE tasks SET status='pending', notes='积分上限已确认，等待提交即梦。', updated_at=? WHERE id=?",
                       (db.now(), task_id))
    connection.execute(
        "INSERT INTO generations (generation_id, task_id, model_channel, variant_config, position_type, spec_applied, "
        "cost, status, retry_count, started_at) VALUES (?, ?, 'jimeng', '{}', ?, '{}', ?, 'pending', 0, ?)",
        (uuid4().hex, task_id, (connection.execute("SELECT position_type FROM tasks WHERE id=?", (task_id,)).fetchone() or ["main"])[0],
         float(points) / 100.0, db.now()))
    engine.wake()
    return True, "已确认积分上限，开始提交即梦。"


def submit(connection, task):
    """提交即梦生成（在 approved 阶段由调度器调用）。"""
    row = connection.execute("SELECT * FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()
    if row is None:
        _fail(connection, task, "任务缺少即梦画布绑定。")
        return
    if account_fingerprint() != row["account_hash"]:
        _fail(connection, task, "当前即梦账号与创建任务时不一致，请恢复原账号。")
        return
    try:
        readback = jimeng.quote(row)
        if readback[1:3] != (row["draft_version"], row["quote_subject"]) or readback[0] != row["approved"]:
            _quote(connection, task, 0, 0, int(task["duration_target"] or 12), task["caption"],
                   "即梦报价已变更，请重新确认。")
            return
        confirmation = jimeng.cli("node", "confirm", "--project-id", row["canvas_id"], "--node-id", row["node_id"],
                                  "--credit-ceiling", str(row["approved"]))
        token, ceiling = confirmation.get("creditConfirmationToken"), confirmation.get("creditCeiling")
        if not isinstance(token, str) or not token or type(ceiling) is not int or not 0 <= ceiling <= row["approved"]:
            raise JimengFlowError("即梦未返回与批准上限相符的积分确认。")
        _update(connection, task, PHASE_SUBMITTING, "generating", "正在提交即梦，按原提交编号回查。",
                next_check=0, poll_since=int(time.time()))
        connection.commit()
        result = jimeng.cli("node", "run", "--project-id", row["canvas_id"], "--node-id", row["node_id"],
                            "--submit-id", row["submit_id"], "--credit-token", token, mutating=True)
        items = result.get("items") or []
        if len(items) != 1 or items[0].get("submitId") != row["submit_id"]:
            raise JimengFlowError("即梦提交回执不完整，正在按原提交回查。")
        if str(items[0].get("state", "")).lower() == "rejected":
            _fail(connection, task, "即梦拒绝了本次生成。")
            return
        _update(connection, task, PHASE_PROCESSING, "generating", "即梦已接收，正在查询生成结果。", next_check=0)
    except (jimeng.JimengError, flow.WorkflowError, JimengFlowError) as error:
        _fail(connection, task, f"即梦提交未完成：{error}", uncertain=True)


def _fail(connection, task, message, uncertain=False):
    from . import engine

    row = connection.execute("SELECT phase FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()
    phase = row["phase"] if row else PHASE_FAILED
    task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone())
    if phase in (PHASE_SUBMITTING, PHASE_PROCESSING) or uncertain:
        connection.execute("UPDATE jimeng_jobs SET next_check=0 WHERE job_id=?", (task["id"],))
        engine.transition(connection, task, "unknown", note=message + " 可按原提交编号回查。", channel="jimeng")
    elif phase == PHASE_QUOTED:
        engine.transition(connection, task, "credit_required", note=message + " 请核对后重新确认积分。", channel="jimeng")
    else:
        engine.transition(connection, task, "failed", note=message, reason="jimeng_failed", channel="jimeng")


def poll(connection):
    """每轮调度检查一次即梦进度；返回是否处理了任务。"""
    now = int(time.time())
    row = connection.execute(
        """SELECT t.*, j.phase AS jimeng_phase, j.next_check FROM tasks t JOIN jimeng_jobs j ON j.job_id=t.id
        WHERE t.generator='jimeng' AND (j.phase IN ('approved','submitting','processing') OR
              (t.status='generating' AND j.phase IN ('preparing','new')))
          AND j.next_check<=? ORDER BY j.next_check LIMIT 1""", (now,)).fetchone()
    if row is None:
        return False
    task = dict(row)
    if task["jimeng_phase"] == PHASE_APPROVED:
        submit(connection, task)
        return True
    jimeng_row = connection.execute("SELECT * FROM jimeng_jobs WHERE job_id=?", (task["id"],)).fetchone()
    try:
        if jimeng_row["poll_since"] and now - jimeng_row["poll_since"] >= 900:
            _fail(connection, task, "等待超过 15 分钟", uncertain=True)
            connection.execute("UPDATE jimeng_jobs SET next_check=? WHERE job_id=?", (now + 60, task["id"]))
            return True
        result = jimeng.cli("operation", "status", jimeng_row["submit_id"], "--project-id", jimeng_row["canvas_id"])
        state_value = str(result.get("state", "")).lower()
        connection.execute("UPDATE jimeng_jobs SET next_check=? WHERE job_id=?", (now + 10, task["id"]))
        if state_value in ("pending", "running", "accepted", ""):
            return True
        if state_value in ("failed", "cancelled", "canceled", "rejected"):
            _fail(connection, task, "即梦生成已结束，未取得可用成片。")
            return True
        resources = [item for item in result.get("resources", [])
                     if str(item.get("state", "")).lower() == "succeeded" and item.get("resourceId")]
        if state_value != "succeeded" or len(resources) != 1:
            raise JimengFlowError("即梦未返回可核验的成片，请按原提交回查。")
        download(connection, task, jimeng_row, resources[0]["resourceId"])
    except (jimeng.JimengError, flow.WorkflowError, JimengFlowError, media.MediaError) as error:
        LOGGER.warning("即梦回查失败 %s: %s", task["id"], error)
        connection.execute("UPDATE jimeng_jobs SET next_check=? WHERE job_id=?", (now + 30, task["id"]))
        _fail(connection, task, f"即梦成片回查未完成：{error}", uncertain=True)
    return True


def download(connection, task, row, resource_id):
    """下载成片 → 规格校验 → 查重预检 → 待检查。"""
    from . import engine

    output = jimeng.cli("resource", "get", "--resource-id", resource_id, "--project-id", row["canvas_id"])
    if (output.get("type") != "video" or not isinstance(output.get("video"), dict)
            or output.get("sourceProjectId", row["canvas_id"]) != row["canvas_id"]):
        raise JimengFlowError("即梦返回的资源无法核验为视频。")
    work = engine.output_dir(task["id"], row["work_asset"])
    work.mkdir(parents=True, exist_ok=True)
    raw = work / "jimeng-original.mp4"
    raw.unlink(missing_ok=True)
    receipt = jimeng.cli("resource", "download", resource_id, "--project-id", row["canvas_id"],
                         "--output", str(raw), timeout=180)
    size = raw.stat().st_size
    if not size or receipt.get("size") != size:
        raise JimengFlowError("即梦下载的文件大小与回执不一致。")
    if receipt.get("sha256") and media.digest(raw) != str(receipt["sha256"]).lower():
        raise JimengFlowError("即梦下载文件未通过哈希核对。")
    (width, height), ratio, _resolution, seconds, plan = video_spec(connection, task)
    metadata = media.probe(raw)
    if (metadata["width"] < width * 0.97 or metadata["height"] < height * 0.97
            or abs(metadata["width"] / metadata["height"] - width / height) > 0.05
            or abs(metadata["duration"] - seconds) > 1.5):
        raise JimengFlowError("即梦成片未通过所选位置的时长、画幅或清晰度校验，原文件已保留。")
    video = work / "video.mp4"
    media.run("-i", raw, "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
              f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-movflags", "+faststart", video)
    media.prepare_frame(media.load_image(raw), work / "cover.jpg", width, height, "contain")
    meta = media.probe(video)
    asset_id = engine.record_asset(connection, task, asset_type="成片", source_level="生成",
                                   reference=str(video), sha256=media.digest(video), path=video,
                                   version=row["work_asset"], size=meta["bytes"])
    connection.execute("UPDATE jimeng_jobs SET phase='ready', output_id=? WHERE job_id=?", (resource_id, task["id"]))
    connection.execute(
        "UPDATE generations SET status='succeeded', output_asset_id=?, finished_at=?, detail=? "
        "WHERE task_id=? AND model_channel='jimeng' AND status IN ('pending','running')",
        (asset_id, db.now(), json.dumps({"resource_id": resource_id, "quote": row["quote"]}), task["id"]))
    cost = float(row["quote"] or 0) / 100.0
    connection.execute("UPDATE generations SET cost=? WHERE task_id=? AND model_channel='jimeng'", (cost, task["id"]))
    connection.execute("UPDATE tasks SET asset=?, ai_label=1, duration_target=?, updated_at=? WHERE id=?",
                       (row["work_asset"], int(meta["duration"]), db.now(), task["id"]))
    task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone())
    outcome, score, detail = dedupe.precheck(connection, task=task, asset_id=asset_id, video_path=video,
                                             caption=task["caption"], settings=db.all_settings(connection))
    db.log(connection, task["shop_id"], "jimeng", "查重预检",
           "通过" if outcome == "pass" else ("预警" if outcome == "warn" else "拦截"),
           task_id=task["id"], detail=f"重复率 {score:.0%}")
    if outcome == "block":
        engine.transition(connection, task, "needs_attention",
                          note=f"即梦成片查重拦截（重复率 {score:.0%}），建议调整首帧或变体策略",
                          reason="dedupe_blocked", channel="jimeng")
        return
    media.make_package(task, work, meta)
    task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone())
    engine.transition(connection, task, "review", note=f"即梦成片已下载并校验，重复率 {score:.0%}", channel="jimeng")
    task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone())
    auto = int(db.get_setting(connection, "auto_approve", 1))
    if auto:
        engine.transition(connection, task, "ready", note="可提交发布", channel="jimeng")
        engine.maybe_queue_publish(connection,
                                   dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()))


def recheck(connection, task_id):
    """按原草稿或原提交编号重新核对。"""
    from . import engine

    task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    row = connection.execute("SELECT * FROM jimeng_jobs WHERE job_id=?", (task_id,)).fetchone()
    if row is None:
        return False, "该任务没有即梦记录。"
    if row["phase"] == PHASE_PREPARING:
        try:
            _, ratio, resolution, seconds, _ = video_spec(connection, task)
            _quote(connection, task, 0, 0, seconds, task["caption"], "草稿已重新核对。")
        except (jimeng.JimengError, JimengFlowError, flow.WorkflowError) as error:
            return False, str(error)
        return True, "已重新核对草稿与报价。"
    if row["phase"] in (PHASE_SUBMITTING, PHASE_PROCESSING):
        connection.execute("UPDATE jimeng_jobs SET next_check=0, poll_since=? WHERE job_id=?",
                           (int(time.time()), task_id))
        engine.transition(connection, task, "generating", note="按原提交编号回查。", channel="jimeng")
        engine.wake()
        return True, "已按原提交编号回查。"
    return False, "当前即梦阶段无可核对内容。"
