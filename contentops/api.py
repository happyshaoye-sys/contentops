"""中台 HTTP 接口：看板、任务、素材、成片、发布、通道、规格、准入、成本与扩展桥接。"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import logging
import os
import re
import sqlite3
import time
import zipfile
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

from flask import Blueprint, Response, abort, jsonify, request, send_file, send_from_directory

import workflow as flow

from . import buyershow_client
from . import (auth, bootstrap, buyershow, channels, const, copywriting, db, dedupe, engine, flywheel,
               flywheel_inputs, media, opportunity_auto, soutui_reports, specs, style_catalog, submissions,
               variants, video_flywheel, videos)

LOGGER = logging.getLogger("contentops.api")
bp = Blueprint("contentops", __name__)
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")


def json_payload(*, allow_any_origin=False):
    """只接受本机同源或浏览器扩展的写操作。"""
    origin = request.headers.get("Origin")
    host = request.host_url.rstrip("/")
    if origin not in (None, host) and not (allow_any_origin and EXTENSION_ORIGIN.match(origin or "")):
        abort(403)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        abort(400)
    return payload


def item_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{6,20}", value))


def shop_key(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-z][a-z0-9_]{0,31}", value))


def rows(cursor):
    return [dict(row) for row in cursor]


def day_starts(offset=0):
    local = datetime.now(timezone.utc) + timedelta(hours=8)
    start = (local - timedelta(days=offset)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (start - timedelta(hours=8)).isoformat(timespec="seconds")


def task_brief(connection, task):
    record = dict(task)
    record["status_label"] = const.STATUS_LABEL.get(record["status"], record["status"])
    record["module_label"] = const.MODULE_LABEL.get(record["module"], record["module"])
    record["position_label"] = const.POSITION_LABEL.get(record["position_type"], record["position_type"])
    record["generator_label"] = const.MODEL_LABEL.get(record["generator"], record["generator"])
    record["channel_label"] = const.CHANNEL_LABEL.get(record["channel_pref"], "")
    record["tags"] = json.loads(record.get("tags") or "[]")
    record["variant"] = json.loads(record.get("variant_config") or "{}")
    record["linked_products"] = json.loads(record.get("product_ids") or "[]")
    record["channel_history"] = json.loads(record.get("channel_history") or "[]")
    record["module_label"] = const.MODULE_LABEL.get(record["module"], record["module"])
    output = db.DATA / "output" / task["id"] / (task["asset"] or "")
    record["has_output"] = (output / "video.mp4").is_file()
    record["has_cover"] = (output / "cover.jpg").is_file()
    record["has_package"] = (output / "package.zip").is_file()
    check = connection.execute(
        "SELECT similarity_score, check_result FROM checks WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
        (task["id"],)).fetchone()
    record["similarity"] = check["similarity_score"] if check else None
    record["check_result"] = check["check_result"] if check else ""
    jimeng_row = connection.execute(
        "SELECT phase, quote, quote_id, subject_label, canvas_url, approved FROM jimeng_jobs WHERE job_id=?",
        (task["id"],)).fetchone()
    if jimeng_row:
        record["jimeng"] = dict(jimeng_row)
    return record


# ------------------------------------------------------------------ 登录 / 会话
@bp.post("/api/login")
def login():
    payload = json_payload()
    username = str(payload.get("username") or "").strip() or auth.USERNAME
    # 密码只在登录这一步去首尾空白：从 txt 复制初始密码时最常带的就是行尾空格/换行，
    # 不去掉的话会一直报"用户名或密码不对"，很容易被当成密码错了。
    password = str(payload.get("password") or "").strip()
    if not password:
        return jsonify(error="请输入密码。"), 400
    with db.connect() as connection:
        try:
            user = auth.authenticate(connection, username, password)
        except ValueError as error:
            return jsonify(error=str(error)), 429
        if user is None:
            return jsonify(error="用户名或密码不对。"), 401
        auth.login_session(user["username"], bool(payload.get("remember")))
        db.log(connection, const.DEFAULT_SHOP, "local", "登录", "成功", detail=user["username"])
    return jsonify(ok=True, username=user["username"], role=user.get("role") or "admin")


@bp.post("/api/logout")
def logout():
    json_payload()
    auth.logout_session()
    return jsonify(ok=True)


@bp.get("/api/me")
def whoami():
    username = auth.current_user()
    if not username:
        return jsonify(ok=False, login_required=True), 401
    with db.connect() as connection:
        user = auth.get_user(connection, username) or {}
    return jsonify(ok=True, username=username, role=user.get("role") or "admin",
                   last_login=user.get("last_login") or "")


@bp.post("/api/password")
def change_password():
    """改密码：必须带原密码。改完当前会话保留，其余会话下次请求会失效（换密钥太重，这里只提示）。"""
    payload = json_payload()
    username = auth.current_user()
    if not username:
        return jsonify(error="需要先登录。", login_required=True), 401
    with db.connect() as connection:
        try:
            auth.change_password(connection, username, str(payload.get("old") or ""),
                                 str(payload.get("new") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        db.log(connection, const.DEFAULT_SHOP, "local", "修改密码", "成功", detail=username)
    return jsonify(ok=True)


# ------------------------------------------------------------------ 健康与总览
@bp.get("/api/dashboard")
def legacy_dashboard():
    """旧版页面兼容：提示刷新到 V2.4 控制台，避免旧标签页反复报错。"""
    return jsonify(deprecated=True, message="中台已升级到 V2.4 控制台，请刷新页面。", jobs=[], counts={})


@bp.get("/api/health")
def health():
    with db.connect() as connection:
        counts = {row["status"]: row["total"] for row in connection.execute(
            "SELECT status, COUNT(*) AS total FROM tasks GROUP BY status")}
        shops = connection.execute("SELECT COUNT(*) FROM shops").fetchone()[0]
    return jsonify(ok=True, time=db.now(), tasks=counts, shops=shops,
                   rpa_online=engine.rpa_online(), version=const.REVISION)


def _buyershow_counts(connection):
    """买家秀/搜推的篇级状态 → 看板口径。

    这批工作不走 `tasks`（走 buyershow_posts + rpa_queue），以前看板因此全是 0。
    这里映射成同一套状态词，直接并进 counts（排队/生成中/待发布/已发布/需人工）。
    """
    mapping = {}
    # 归档（标记为不再处理）的篇不计入「需要人工处理」，否则横幅那个数永远降不下来
    for row in connection.execute(
            "SELECT status, publish, soutui_status, COUNT(*) AS total FROM buyershow_posts"
            " WHERE COALESCE(archived_at,'')=''"
            " GROUP BY status, publish, soutui_status"):
        status = str(row["status"] or "")
        publish = str(row["publish"] or "")
        soutui = str(row["soutui_status"] or "")
        total = int(row["total"] or 0)
        if soutui == "slot_full":
            key = "needs_attention"    # 搜推坑位已满：即使光合发过了，也需要人工腾坑再发
        elif status == "failed" or publish == "upload_failed":
            # 出图失败的篇 `publish` 还停在 pending/space_ready，以前会掉进下面的 "ready"，
            # 于是"失败"被当成"待发布"（4 篇失败被算成待发布，看板少报 4 条需人工）
            key = "failed"
        elif soutui == "published" or publish == "published":
            key = "submitted"          # 已发布（光合/搜推任一成功）
        elif publish in ("space_ready", "uploaded", "uploading", "pending",
                         "guanghe_publishing", "video_publishing"):
            key = "ready"              # 待发布 / 发布中
        elif status in ("new", "submitted", "generating"):
            key = "generating"
        elif status == "generated":
            key = "ready"
        else:
            key = "unknown"
        mapping[key] = mapping.get(key, 0) + total
    return mapping


def _buyershow_today(connection, start, end=None):
    """今天的出图篇数 / 已发布篇数 / 坑位满（拦截）篇数。

    注意别用 `updated_at` 一把梭：搜推跑完也会刷新同一篇的 updated_at，
    会把"昨天发的光合"算成今天发布。ω搜推用 `soutui_at` 这个专用时间戳，光合那条再排掉。
    表可能还没建（全新安装、还没跑过买家秀/视频），这类查询一律按 0 处理，不让看板 500。
    """
    tail = " AND updated_at < ?" if end else ""
    args = (start, end) if end else (start,)

    def one(sql):
        try:
            return connection.execute(sql + tail, args).fetchone()[0]
        except sqlite3.OperationalError:      # no such table
            return 0

    produced = one("SELECT COUNT(*) FROM buyershow_posts WHERE status='generated' AND updated_at>=?")
    blocked = one("SELECT COUNT(*) FROM buyershow_posts WHERE soutui_status='slot_full' AND updated_at>=?")
    try:
        videos = connection.execute(
            "SELECT COUNT(*) FROM video_assets WHERE created_at>=?" + ("AND created_at < ?" if end else ""),
            args).fetchone()[0]
    except sqlite3.OperationalError:
        videos = 0
    soutui_tail = " AND soutui_at < ?" if end else ""
    soutui_args = (start, end) if end else (start,)
    both_tail = " AND soutui_at < ?" if end else ""
    both_args = (start, end, start, end) if end else (start, start)

    def one(sql, sql_args):
        try:
            return connection.execute(sql, sql_args).fetchone()[0]
        except sqlite3.OperationalError:
            return 0

    soutui_published = one(
        "SELECT COUNT(*) FROM buyershow_posts WHERE soutui_status='published'"
        " AND soutui_at IS NOT NULL AND soutui_at>=?" + soutui_tail, soutui_args)
    guanghe_published = one(
        "SELECT COUNT(*) FROM buyershow_posts WHERE publish='published' AND updated_at>=?"
        + (" AND updated_at < ?" if end else "")
        + " AND (soutui_at IS NULL OR soutui_at < ?)" + both_tail, both_args)
    return {"produced": int(produced) + int(videos), "published": int(soutui_published) + int(guanghe_published),
            "blocked": int(blocked), "videos": int(videos)}


def _buyershow_funnel(connection):
    """买家秀产出分层：按出口拆开（2026-12-08 运营要求）。

    页面原来的「位置分层产出」只查 `tasks` 表（视频老链路），而买家秀/搜推根本不写
    `tasks`，所以那块对买家秀永远是 0。这里直接看 `buyershow_posts` 的三个出口。

    注意：光合与搜推**各自独立计数**，同一篇两边都发过会各记一次；
    「待发布」只算已出图、且两边都没发过的。
    """
    total = guanghe = soutui = ready = generating = attention = 0
    try:
        rows = connection.execute(
            "SELECT status, publish, soutui_status, COUNT(*) AS total FROM buyershow_posts"
            " GROUP BY status, publish, soutui_status").fetchall()
    except sqlite3.OperationalError:          # 全新安装还没建表
        rows = []
    for row in rows:
        status = str(row["status"] or "")
        publish = str(row["publish"] or "")
        soutui_status = str(row["soutui_status"] or "")
        count = int(row["total"] or 0)
        total += count
        if publish == "published":
            guanghe += count
        if soutui_status == "published":
            soutui += count
        if soutui_status == "slot_full" or status == "failed" or publish == "upload_failed":
            attention += count
        elif status == "generated" and publish != "published" and soutui_status != "published":
            ready += count
        elif status in ("new", "submitted", "generating"):
            generating += count
    return {"total": total, "guanghe": guanghe, "soutui": soutui,
            "ready": ready, "generating": generating, "attention": attention}

def _content_funnel(connection):
    """内容产出分层：把「生图中心（图文）」和「视频仓库（视频）」两个源合起来统计。

    这两个源各自独立：
      图文 → buyershow_posts（publish = 光合，soutui_status = 搜推）
      视频 → video_targets（target = main / soutui / guanghe）
    同一篇/同一条视频可能发到多个出口，所以各桶**独立计数**，相加不等于总数。
    """
    stats = {"total": 0, "guanghe": 0, "soutui": 0, "video_main": 0,
             "video_guanghe": 0, "video_soutui": 0,
             "ready": 0, "generating": 0, "attention": 0}

    # ---- 图文（生图中心 / 买家秀批次）
    try:
        posts = connection.execute(
            "SELECT status, publish, soutui_status, COUNT(*) AS total FROM buyershow_posts"
            " GROUP BY status, publish, soutui_status").fetchall()
    except sqlite3.OperationalError:          # 表还没建
        posts = []
    for row in posts:
        status = str(row["status"] or "")
        publish = str(row["publish"] or "")
        soutui_status = str(row["soutui_status"] or "")
        count = int(row["total"] or 0)
        stats["total"] += count
        if publish == "published":
            stats["guanghe"] += count
        if soutui_status == "published":
            stats["soutui"] += count
        if soutui_status == "slot_full" or status == "failed" or publish == "upload_failed":
            stats["attention"] += count
        elif status == "generated" and publish != "published" and soutui_status != "published":
            stats["ready"] += count
        elif status in ("new", "submitted", "generating"):
            stats["generating"] += count

    # ---- 视频（视频仓库）
    try:
        videos = connection.execute(
            "SELECT target, status, COUNT(*) AS total FROM video_targets"
            " GROUP BY target, status").fetchall()
    except sqlite3.OperationalError:
        videos = []
    published_states = ("submitted", "done", "occupied")
    for row in videos:
        target = str(row["target"] or "")
        status = str(row["status"] or "")
        count = int(row["total"] or 0)
        if status in published_states:
            if target == "main":
                stats["video_main"] += count
            elif target == "guanghe":
                stats["video_guanghe"] += count
            elif target == "soutui":
                stats["video_soutui"] += count
        elif status in ("idle", "checked"):
            stats["ready"] += count
        elif status in ("queued", "running"):
            stats["generating"] += count
        elif status in ("review", "failed"):
            stats["attention"] += count
    return stats

def _content_funnel_v2(connection):
    """内容产出分层（修正版）：图文按篇、视频按条去重。

    修正要点（2026-12-08 运营反馈「532 待发布找不到素材」）：
      · 视频登记时每条会建 3 个坑位（main/soutui/guanghe），初始都是 idle；
        旧口径把 idle 当成「待发布」，导致 1 条视频被数 3 次、数字虚高。
      · 现在视频一律按 video_id 去重：某出口真发成功了才计一条；
        「一条都没发出去」的视频才计入 video_backlog。
      · 出图中只算图文（视频坑位的 queued/running 多为历史残留，不统计）。
    """
    stats = {"total": 0, "guanghe": 0, "soutui": 0, "video_main": 0,
             "video_guanghe": 0, "video_soutui": 0,
             "ready": 0, "generating": 0, "attention": 0, "video_backlog": 0}

    posts_total = 0
    try:
        posts = connection.execute(
            "SELECT status, publish, soutui_status, COUNT(*) AS total FROM buyershow_posts"
            " GROUP BY status, publish, soutui_status").fetchall()
    except sqlite3.OperationalError:          # 表还没建
        posts = []
    for row in posts:
        status = str(row["status"] or "")
        publish = str(row["publish"] or "")
        soutui_status = str(row["soutui_status"] or "")
        count = int(row["total"] or 0)
        posts_total += count
        if publish == "published":
            stats["guanghe"] += count
        if soutui_status == "published":
            stats["soutui"] += count
        if soutui_status == "slot_full" or status == "failed" or publish == "upload_failed":
            stats["attention"] += count
        elif status == "generated" and publish != "published" and soutui_status != "published":
            stats["ready"] += count
        elif status in ("new", "submitted", "generating"):
            stats["generating"] += count

    # 视频：按 video_id 聚合，一条视频只算一次
    try:
        targets = connection.execute(
            "SELECT video_id, target, status FROM video_targets").fetchall()
    except sqlite3.OperationalError:
        targets = []
    per_video = {}
    for row in targets:
        per_video.setdefault(str(row["video_id"] or ""), []).append(
            (str(row["target"] or ""), str(row["status"] or "")))
    published_states = ("submitted", "done", "occupied")
    for items in per_video.values():
        done_targets = {target for target, status in items if status in published_states}
        if "main" in done_targets:
            stats["video_main"] += 1
        if "guanghe" in done_targets:
            stats["video_guanghe"] += 1
        if "soutui" in done_targets:
            stats["video_soutui"] += 1
        if any(status in ("review", "failed") for _target, status in items):
            stats["attention"] += 1
        elif not done_targets:
            stats["video_backlog"] += 1
    stats["total"] = posts_total + len(per_video)
    return stats




def _content_funnel_v3(connection):
    """内容产出分层（第三版，2026-12-08 按体检结果改口径）。

    体检发现（tools/publish_stats.py 实测）：
      · publishes 台账只有 7 行、最后一次 11-26 → 早已不写，不能用
      · buyershow_posts.publish='published' 只有 57，而 rpa_queue 里
        content_publish done 有 228 → 这一列回写不全
      · 所以「发了多少」一律以 **rpa_queue 的 done 记录**为准（执行端真实干过什么）
      · 视频坑位大量卡在 queued / idle，单独作为「视频排队中」「视频未发布」暴露
    """
    def queue_done(action):
        try:
            return int(connection.execute(
                "SELECT COUNT(*) FROM rpa_queue WHERE action=? AND status='done'",
                (action,)).fetchone()[0])
        except sqlite3.OperationalError:
            return 0

    def queue_failed(action):
        try:
            return int(connection.execute(
                "SELECT COUNT(*) FROM rpa_queue WHERE action=? AND status='failed'",
                (action,)).fetchone()[0])
        except sqlite3.OperationalError:
            return 0

    stats = {
        "guanghe": queue_done("content_publish"),          # 光合（图文+视频）累计成功
        "soutui": queue_done("soutui_image"),              # 搜推图文
        "video_main": queue_done("attach_basic_video"),     # 主图视频位
        "video_soutui": queue_done("soutui_video"),         # 搜推视频
        "video_guanghe": 0,                                 # 已并入 guanghe，仅占位
        "attention": (queue_failed("content_publish") + queue_failed("soutui_image")
                      + queue_failed("soutui_video") + queue_failed("attach_basic_video")),
        "ready": 0, "generating": 0, "video_backlog": 0, "video_queued": 0, "total": 0,
    }

    # 图文待发布：已出图、且两侧都没回写成 published（注意：回写不全，只能作参考）
    try:
        stats["ready"] = int(connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE status='generated'"
            " AND COALESCE(publish,'')<>'published'"
            " AND COALESCE(soutui_status,'')<>'published'").fetchone()[0])
        stats["total"] += int(connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts").fetchone()[0])
    except sqlite3.OperationalError:
        pass

    # 视频：按 video_id 去重
    try:
        targets = connection.execute("SELECT video_id, status FROM video_targets").fetchall()
    except sqlite3.OperationalError:
        targets = []
    per_video = {}
    for row in targets:
        per_video.setdefault(str(row["video_id"] or ""), []).append(str(row["status"] or ""))
    published_states = ("submitted", "done", "occupied")
    for states in per_video.values():
        if any(state in published_states for state in states):
            continue
        if any(state in ("queued", "running") for state in states):
            stats["video_queued"] += 1
        else:
            stats["video_backlog"] += 1
    stats["total"] += len(per_video)

    # 需人工：执行失败 + 搜推坑位已满（篇）
    try:
        stats["attention"] += int(connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE soutui_status='slot_full'").fetchone()[0])
    except sqlite3.OperationalError:
        pass
    return stats


@bp.post("/api/videos/sync-guanghe")
def videos_sync_guanghe_start():
    """把待确认的「光合视频」作品 ID 交给执行端回采（异步，立刻返回 rpa_id）。"""
    payload = json_payload() or {}
    shop = str(payload.get("shop") or "")
    raw_ids = payload.get("video_ids")
    video_ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else []
    if not video_ids:
        return jsonify(ok=False, error="先勾选要回采的视频"), 400
    with db.connect() as connection:
        try:
            result = videos.guanghe_sync_enqueue(connection, shop, video_ids)
        except Exception as error:  # noqa: BLE001
            return jsonify(ok=False, error=f"排队失败：{str(error)[:160]}"), 500
    if not result.get("rpa_id"):
        return jsonify(ok=True, queued=False,
                       message=(f"选中的 {len(video_ids)} 条里没有待回采的光合视频："
                                "已确认发布的无需再查，没有作品 ID 的暂时无法回查"))
    engine.wake()
    return jsonify(ok=True, queued=True, **result,
                   message=f"已排队回采 {result['works']} 个作品")


@bp.get("/api/videos/sync-guanghe/state")
def videos_sync_guanghe_state():
    """查回采进度；执行端完成时顺便把结果写回 video_targets。"""
    rpa_id = str(request.args.get("rpa_id") or "").strip()
    if not rpa_id:
        return jsonify(ok=False, error="缺少 rpa_id"), 400
    raw_ids = str(request.args.get("video_ids") or "")
    video_ids = [item for item in (part.strip() for part in raw_ids.split(",")) if item]
    with db.connect() as connection:
        try:
            state = videos.guanghe_sync_state(connection, rpa_id, video_ids)
        except Exception as error:  # noqa: BLE001
            return jsonify(ok=False, error=f"回采失败：{str(error)[:160]}"), 500
    return jsonify(ok=True, **state)


@bp.post("/api/videos/guanghe/delete-rejected")
def videos_guanghe_delete_rejected():
    """一键删除已确认公域审核不通过的光合作品；只处理带作品 ID 的审核失败行。"""
    from . import videos as videos_module

    payload = json_payload() or {}
    raw_ids = payload.get("video_ids")
    video_ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else None
    with db.connect() as connection:
        try:
            result = videos_module.guanghe_delete_rejected(
                connection, shop_id=str(payload.get("shop") or ""), video_ids=video_ids)
        except Exception as error:  # noqa: BLE001
            return jsonify(ok=False, error=f"删除排队失败：{str(error)[:160]}"), 500
    if not result.get("rpa_id"):
        return jsonify(ok=True, queued=False, **result)
    engine.wake()
    return jsonify(ok=True, queued=True, **result)


@bp.get("/api/videos/guanghe/delete-rejected/state")
def videos_guanghe_delete_state():
    """查审核不通过作品的删除进度，并在完成时把 deleted 写回视频仓库。"""
    from . import videos as videos_module

    rpa_id = str(request.args.get("rpa_id") or "").strip()
    if not rpa_id:
        return jsonify(ok=False, error="缺少 rpa_id"), 400
    with db.connect() as connection:
        state = videos_module.guanghe_delete_state(connection, rpa_id)
    return jsonify(ok=True, **state)


_FUNNEL_POST_SQL = {
    "guanghe": "publish='published'",
    "soutui": "soutui_status='published'",
    "ready": ("status='generated' AND COALESCE(publish,'')<>'published'"
              " AND COALESCE(soutui_status,'')<>'published'"),
    "generating": "status IN ('new','submitted','generating')",
    "attention": ("soutui_status='slot_full' OR status='failed' OR publish='upload_failed'"),
}


@bp.get("/api/funnel/detail")
def funnel_detail():
    """内容产出分层 → 明细。给总览看板上每个数字提供「能点进去看到具体记录」的出口。

    用法：/api/funnel/detail?bucket=ready&limit=200
    bucket：guanghe / soutui / ready / generating / attention / video / video_main /
            video_soutui / video_guanghe / video_backlog
    """
    bucket = str(request.args.get("bucket") or "ready").strip()
    try:
        limit = max(1, min(int(request.args.get("limit") or 300), 2000))
    except (TypeError, ValueError):
        limit = 300
    with db.connect() as connection:
        if bucket in _FUNNEL_POST_SQL:
            condition = _FUNNEL_POST_SQL[bucket]
            records = rows(connection.execute(
                "SELECT run_id, product_id, idx, status, publish, soutui_status,"
                f" error, updated_at FROM buyershow_posts WHERE {condition}"
                " ORDER BY updated_at DESC LIMIT ?", (limit,)))
            total = connection.execute(
                f"SELECT COUNT(*) FROM buyershow_posts WHERE {condition}").fetchone()[0]
            return jsonify(ok=True, bucket=bucket, kind="post", total=int(total),
                           count=len(records), rows=records)

        if bucket in ("video", "video_main", "video_soutui", "video_guanghe", "video_backlog"):
            published_states = "('submitted','done','occupied')"
            if bucket == "video_backlog":
                sql = ("SELECT a.video_id, a.product_id, a.path, a.created_at FROM video_assets a"
                       " WHERE NOT EXISTS (SELECT 1 FROM video_targets t WHERE t.video_id=a.video_id"
                       f" AND t.status IN {published_states})"
                       " ORDER BY a.created_at DESC LIMIT ?")
            elif bucket == "video":
                sql = ("SELECT DISTINCT a.video_id, a.product_id, a.path, a.created_at"
                       " FROM video_assets a JOIN video_targets t ON t.video_id=a.video_id"
                       f" WHERE t.status IN {published_states}"
                       " ORDER BY a.created_at DESC LIMIT ?")
            else:
                target = bucket.split("_", 1)[1]
                sql = ("SELECT DISTINCT a.video_id, a.product_id, a.path, a.created_at"
                       " FROM video_assets a JOIN video_targets t ON t.video_id=a.video_id"
                       f" WHERE t.target='{target}' AND t.status IN {published_states}"
                       " ORDER BY a.created_at DESC LIMIT ?")
            records = rows(connection.execute(sql, (limit,)))
            return jsonify(ok=True, bucket=bucket, kind="video", total=len(records),
                           count=len(records), rows=records)

        return jsonify(ok=False, error="未知 bucket",
                       buckets=sorted(_FUNNEL_POST_SQL) + ["video", "video_main",
                                                           "video_soutui", "video_guanghe",
                                                           "video_backlog"]), 400


@bp.get("/api/overview/soutui")
def overview_soutui():
    root = Path(os.environ.get("CONTENTOPS_SOUTUI_REPORT_DIR") or soutui_reports.REPORT_DIR)
    try:
        return jsonify(soutui_reports.overview(root, datetime.fromisoformat(flywheel.business_day()).date(),
                                               request.args.get("date")))
    except LookupError as exc:
        return jsonify(error=str(exc)), 404
    except OSError:
        LOGGER.exception("无法访问搜推报表目录")
        return jsonify(error="无法访问搜推报表目录，请检查本机数据路径和读取权限"), 503


@bp.get("/api/overview")
def overview():
    today, since = db.today(), day_starts()
    yesterday = day_starts(1)
    with db.connect() as connection:
        settings = db.all_settings(connection)
        counts = {row["status"]: row["total"] for row in connection.execute(
            "SELECT status, COUNT(*) AS total FROM tasks GROUP BY status")}
        today_rows = rows(connection.execute(
            "SELECT position_type, status, COUNT(*) AS total FROM tasks WHERE created_at>=? GROUP BY position_type, status",
            (since,)))
        produced_today = connection.execute(
            "SELECT COUNT(*) FROM assets WHERE asset_type='成片' AND created_at>=?", (since,)).fetchone()[0]
        produced_yesterday = connection.execute(
            "SELECT COUNT(*) FROM assets WHERE asset_type='成片' AND created_at>=? AND created_at<?",
            (yesterday, since)).fetchone()[0]
        published_today = connection.execute(
            "SELECT COUNT(*) FROM publishes WHERE status IN ('submitted','published') AND created_at>=?",
            (since,)).fetchone()[0]
        published_yesterday = connection.execute(
            "SELECT COUNT(*) FROM publishes WHERE status IN ('submitted','published') AND created_at>=? AND created_at<?",
            (yesterday, since)).fetchone()[0]
        checks_today = rows(connection.execute(
            "SELECT check_result, COUNT(*) AS total FROM checks WHERE created_at>=? GROUP BY check_result", (since,)))
        # 买家秀/搜推不走 tasks，单独汇总再并进去（否则看板永远是 0）
        buyershow_counts = _buyershow_counts(connection)
        buyershow_funnel = _content_funnel_v2(connection)
        # 横幅里那 N 条「买家秀/搜推需要人工处理」到底由什么组成：
        # needs_attention 全是搜推坑位已满（平台限制，重试没用），failed 是出图/上传失败。
        # 以前只给一个合计，页面上对不上号（2026-12-17 用户反馈「100 条没办法定位」）。
        buyershow_attention_detail = {
            "slot_full": int(buyershow_counts.get("needs_attention", 0)),
            "failed": int(buyershow_counts.get("failed", 0)),
        }
        task_attention = sum(counts.get(code, 0) for code in
                             ("failed", "needs_attention", "circuit_open", "unknown"))
        for state_key, state_total in buyershow_counts.items():
            counts[state_key] = counts.get(state_key, 0) + state_total
        bs_today = _buyershow_today(connection, since)
        bs_yesterday = _buyershow_today(connection, yesterday, since)
        produced_today += bs_today["produced"]
        produced_yesterday += bs_yesterday["produced"]
        published_today += bs_today["published"]
        published_yesterday += bs_yesterday["published"]
        # 坑位已满的篇已经算进 counts.needs_attention（"需人工处理"），不再混进"拦截率"，
        # 否则没跑过 checks 的日子里拦截率会凭空变成 100%
        cost_today = connection.execute("SELECT COALESCE(SUM(cost),0) FROM generations WHERE started_at>=?",
                                        (since,)).fetchone()[0]
        cost_week = connection.execute("SELECT COALESCE(SUM(cost),0) FROM generations WHERE started_at>=?",
                                       (day_starts(6),)).fetchone()[0]
        durations = rows(connection.execute(
            """SELECT position_type, COUNT(*) AS total, AVG(duration_ms) AS average FROM generations
            WHERE status='succeeded' AND started_at>=? GROUP BY position_type""", (day_starts(6),)))
        queue = rows(connection.execute(
            "SELECT module, position_type, COUNT(*) AS total FROM tasks WHERE status IN ('pending','fetching','generating') GROUP BY module, position_type"))
        channels_view = _channels_view(connection)
        alerts = rows(connection.execute(
            "SELECT * FROM alerts WHERE acked_at IS NULL ORDER BY created_at DESC LIMIT 8"))
        shops = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
        per_product = rows(connection.execute(
            """SELECT p.task_id, t.product_id, t.style_code, t.position_type, COUNT(*) AS total
            FROM publishes p JOIN tasks t ON t.id=p.task_id
            WHERE p.created_at>=? AND p.status IN ('submitted','published')
            GROUP BY p.task_id ORDER BY total DESC LIMIT 5""", (since,)))
        recent = rows(connection.execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT 12"))
        history = []
        for offset in range(6, -1, -1):
            start = day_starts(offset)
            end = day_starts(offset - 1) if offset else db.now()
            # 2026-12-23：_buyershow_today 一天要算两次（produced / published 各调一次），
            # 7 天就是 14 次、约 0.7 秒 —— 页面每 7 秒轮询一次 /api/overview，
            # 这就是「图文飞轮加载慢」里最大的那块。一天只调一次。
            bs_day = _buyershow_today(connection, start, end)
            history.append({
                "date": start[:10],
                "produced": connection.execute(
                    "SELECT COUNT(*) FROM assets WHERE asset_type='成片' AND created_at>=? AND created_at<?",
                    (start, end)).fetchone()[0] + bs_day["produced"],
                "published": connection.execute(
                    "SELECT COUNT(*) FROM publishes WHERE status IN ('submitted','published') AND created_at>=? AND created_at<?",
                    (start, end)).fetchone()[0] + bs_day["published"],
                "blocked": connection.execute(
                    "SELECT COUNT(*) FROM checks WHERE check_result='block' AND created_at>=? AND created_at<?",
                    (start, end)).fetchone()[0],
                "cost": round(connection.execute(
                    "SELECT COALESCE(SUM(cost),0) FROM generations WHERE started_at>=? AND started_at<?",
                    (start, end)).fetchone()[0], 2),
            })
        readiness = []
        for module in const.MODULE_CODES:
            total = connection.execute(
                "SELECT COUNT(*) FROM readiness_checks WHERE module=? AND result IN ('通过','降级')", (module,)).fetchone()[0]
            readiness.append({"module": module, "label": const.MODULE_LABEL[module], "passed": total, "total": 6})

    position_rows = []
    for position, label in const.POSITIONS:
        bucket = [row for row in today_rows if row["position_type"] == position]
        by_status = {row["status"]: row["total"] for row in bucket}
        duration = next((row for row in durations if row["position_type"] == position), None)
        position_rows.append({
            "position_type": position,
            "label": label,
            "tasks": sum(by_status.values()),
            "produced": by_status.get("ready", 0) + by_status.get("review", 0) + by_status.get("published", 0) + by_status.get("submitted", 0),
            "published": by_status.get("published", 0) + by_status.get("submitted", 0),
            "failed": by_status.get("failed", 0) + by_status.get("needs_attention", 0),
            "average_seconds": round((duration or {}).get("average", 0) / 1000, 1),
        })

    total_checks = sum(row["total"] for row in checks_today) or 0
    blocked = sum(row["total"] for row in checks_today if row["check_result"] == "block")
    budget = float(settings.get("daily_budget", 300))
    return jsonify(
        generated_at=db.now(),
        today=today,
        counts=counts,
        kpi={
            "produced_today": produced_today,
            "produced_yesterday": produced_yesterday,
            "target": int(settings.get("daily_target", 100)),
            "published_today": published_today,
            "published_yesterday": published_yesterday,
            "cost_today": round(float(cost_today), 2),
            "cost_week": round(float(cost_week), 2),
            "budget": budget,
            "unit_cost": round(float(cost_today) / published_today, 2) if published_today else 0.0,
            "block_rate": round(blocked / total_checks, 3) if total_checks else 0.0,
            "checks_today": total_checks,
            "active": sum(counts.get(code, 0) for code in const.ACTIVE),
            "attention": counts.get("needs_attention", 0) + counts.get("failed", 0) + counts.get("circuit_open", 0),
            # 横幅以前只说"有 N 个任务需要人工处理"，但 N 是「tasks 表 + 买家秀链路」的合计，
            # 而去「生产任务」页只看到 tasks 那部分，数字自然对不上。这里把构成拆开给前端。
            "attention_tasks": task_attention,
            "attention_buyershow": max(0, (counts.get("needs_attention", 0)
                                           + counts.get("failed", 0)
                                           + counts.get("circuit_open", 0)) - task_attention),
            # 明细：坑位已满 / 出图失败各多少条（横幅直接写出来，并指明去「跨批次找篇」看）
            "attention_buyershow_detail": buyershow_attention_detail,
            "rpa_online": engine.rpa_online(),
        },
        positions=position_rows,
        buyershow_funnel=buyershow_funnel,
        queue=queue,
        channels=channels_view,
        alerts=alerts,
        shops=shops,
        hot_products=per_product,
        history=history,
        recent=[_brief(row) for row in recent],
        readiness=readiness,
    )


def _brief(row):
    record = dict(row)
    record["status_label"] = const.STATUS_LABEL.get(record["status"], record["status"])
    record["module_label"] = const.MODULE_LABEL.get(record["module"], record["module"])
    record["position_label"] = const.POSITION_LABEL.get(record["position_type"], record["position_type"])
    record["generator_label"] = const.MODEL_LABEL.get(record["generator"], record["generator"])
    return record


# ------------------------------------------------------------------ 任务
@bp.get("/api/tasks")
def list_tasks():
    status = request.args.get("status", "")
    module = request.args.get("module", "")
    shop = request.args.get("shop", "")
    position = request.args.get("position", "")
    keyword = request.args.get("q", "").strip()
    limit = min(300, max(1, int(request.args.get("limit", 120))))
    where, params = [], []
    if status == "active":
        where.append(f"status IN ({','.join('?' * len(const.ACTIVE))})")
        params.extend(const.ACTIVE)
    elif status == "attention":
        where.append("status IN ('needs_attention','failed','circuit_open','unknown')")
    elif status and status in const.STATUS_LABEL:
        where.append("status=?")
        params.append(status)
    if module in const.MODULE_CODES:
        where.append("module=?")
        params.append(module)
    if shop:
        where.append("shop_id=?")
        params.append(shop)
    if position in const.POSITION_CODES:
        where.append("position_type=?")
        params.append(position)
    if keyword:
        where.append("(product_id LIKE ? OR style_code LIKE ? OR title LIKE ?)")
        params.extend([f"%{keyword}%"] * 3)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db.connect() as connection:
        records = [task_brief(connection, row) for row in connection.execute(
            f"SELECT * FROM tasks {clause} ORDER BY updated_at DESC LIMIT ?", (*params, limit))]
        counts = {row["status"]: row["total"] for row in connection.execute(
            "SELECT status, COUNT(*) AS total FROM tasks GROUP BY status")}
        modules = {row["module"]: row["total"] for row in connection.execute(
            "SELECT module, COUNT(*) AS total FROM tasks GROUP BY module")}
        shops = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
        settings = db.all_settings(connection)
        guard = {row["shop_id"]: dict(row) for row in connection.execute("SELECT * FROM shop_guard")}
    return jsonify(tasks=records, counts=counts, modules=modules, shops=shops,
                   statuses=[{"code": code, "label": label} for code, label in const.STATUSES],
                   positions=[{"code": code, "label": label} for code, label in const.POSITIONS],
                   position_targets=const.POSITION_TARGET,
                   material_modules=[{"code": code, "label": const.MODULE_LABEL[code],
                                      "note": const.MODULE_MODE[code]["note"]} for code in const.MATERIAL_MODULES],
                   batch_modules=[{"code": code, "label": const.MODULE_LABEL[code],
                                   "note": const.MODULE_MODE[code]["note"]} for code in const.BATCH_MODULES],
                   guards=guard, settings={"daily_target": settings.get("daily_target")})


@bp.post("/api/tasks")
def create_tasks():
    payload = json_payload()
    raw = payload.get("product_ids")
    values = raw if isinstance(raw, list) else re.split(r"[\s,，;；]+", str(raw or "").strip())
    product_ids = list(dict.fromkeys(value.strip() for value in values if value and value.strip()))
    product_ids = [re.sub(r"^.*?[?&]id=(\d+).*$", r"\1", value) for value in product_ids]
    if not 1 <= len(product_ids) <= 50 or any(not item_id(value) for value in product_ids):
        return jsonify(error="每次可提交 1–50 个纯数字商品 ID（也可粘贴商品链接）。"), 400
    shop_id = payload.get("shop_id", const.DEFAULT_SHOP)
    if not shop_key(shop_id):
        return jsonify(error="店铺标识无效。"), 400
    requested = payload.get("position_types") or [payload.get("position_type", "main")]
    if isinstance(requested, str):
        requested = [requested]
    if not isinstance(requested, list) or not 1 <= len(requested) <= len(const.POSITION_CODES):
        return jsonify(error="请选择 1–5 个内容位置。"), 400
    positions = []
    for value in requested:
        if value not in const.POSITION_CODES:
            return jsonify(error=f"未知内容位置：{value}"), 400
        if value not in positions:
            positions.append(value)
    position = positions[0]
    # 模块默认按每个内容位置各自推导（位置唯一决定归属模块）；显式传入 module 时才统一覆盖
    explicit_module = payload.get("module") or ""
    module = explicit_module or const.POSITION_MODULE.get(position, "soutui")
    if module not in const.MODULE_CODES:
        return jsonify(error="请选择业务模块。"), 400
    if module in const.BATCH_MODULES:
        return jsonify(
            error=f"{const.MODULE_LABEL[module]}不产出视频素材，请到「五大模块」页做批量提报/报名，"
                  f"不要在本页建生产任务。",
        ), 400
    generator = payload.get("generator", "template")
    if generator not in const.MODEL_LABEL:
        return jsonify(error="请选择视频生成通道。"), 400
    if generator == "jimeng":
        from . import jimengflow

        with db.connect() as connection:
            ready = jimengflow.state(connection)
        if not ready.get("ready"):
            return jsonify(error="即梦通道未就绪：" + str(ready.get("reason") or "请先在系统设置里验证即梦连接。")), 409
    if generator == "seedance" and not flow.ark_enabled():
        return jsonify(error="火山方舟通道未配置，请先在系统设置里填写 API Key 与模型 ID。"), 409
    count = payload.get("count", 1)
    if not isinstance(count, int) or not 1 <= count <= 5:
        return jsonify(error="单商品任务数应为 1–5（平台硬上限 5 条/天）。"), 400
    batch = str(payload.get("batch_id") or "").strip() or f"B{datetime.now().strftime('%m%d%H%M')}"
    if not re.fullmatch(r"[\w.\-]{1,64}", batch):
        return jsonify(error="批次编码只允许字母、数字、下划线、点和短横线。"), 400
    publish_channel = payload.get("publish_channel") or const.POSITION_DEFAULT_CHANNEL.get(position, "guanghe")
    ratio = payload.get("ratio") or ""
    duration = payload.get("duration")
    created, duplicates, missing = [], [], []
    message = ""
    with db.connect() as connection:
        if connection.execute("SELECT 1 FROM shops WHERE shop_id=?", (shop_id,)).fetchone() is None:
            return jsonify(error="店铺不存在，请先在设置中登记店铺。"), 404
        # 款号映射按店铺存，但商品池是共用的：本店没有的回退到默认店铺 local，
        # 否则在集团店建单会出现「明明有映射却说缺映射」。
        mappings = {row["product_id"]: row["style_code"] for row in connection.execute(
            "SELECT product_id, style_code FROM style_mappings WHERE shop_id=?", (const.DEFAULT_SHOP,))}
        mappings.update({row["product_id"]: row["style_code"] for row in connection.execute(
            "SELECT product_id, style_code FROM style_mappings WHERE shop_id=?", (shop_id,))})
        queue_depth = connection.execute(
            "SELECT COUNT(*) FROM tasks WHERE status IN ('pending','fetching','generating')").fetchone()[0]
        priority = 70 if not queue_depth else 50
        for product in product_ids:
            style_code = mappings.get(product)
            if not style_code:
                missing.append(product)
                continue
            for current in positions:
                current_module = explicit_module or const.POSITION_MODULE.get(current, "soutui")
                channel = (payload.get("publish_channel")
                           or const.POSITION_DEFAULT_CHANNEL.get(current, "guanghe"))
                for index in range(count):
                    suffix = "" if index == 0 else f"-{index + 1}"
                    position_tag = "" if len(positions) == 1 else f"-{current}"
                    task_id = uuid4().hex
                    batch_id = f"{batch}{position_tag}{suffix}"
                    try:
                        connection.execute(
                            """INSERT INTO tasks
                            (id, shop_id, product_id, style_code, module, position_type, spec_id, status, priority,
                             daily_quota, channel_pref, generator, batch_id, variant_id, ratio, duration_target,
                             title, publish_channel, product_ids, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, 1, '', ?, ?, ?, ?, ?, '', ?, ?, ?, ?)""",
                            (task_id, shop_id, product, style_code, current_module, current, specs.spec_id(current),
                             priority, generator, batch_id, f"{current}-{index}",
                             ratio, duration, channel, json.dumps([product]), db.now(), db.now()))
                    except sqlite3.IntegrityError:
                        duplicates.append(f"{product}{position_tag}{suffix}")
                        continue
                    db.log(connection, shop_id, "local", "创建生产任务", "排队", task_id=task_id,
                           detail=f"{const.MODULE_LABEL[current_module]} · {const.POSITION_LABEL[current]} · {batch_id}")
                    created.append({"id": task_id, "product_id": product, "style_code": style_code,
                                    "position_type": current, "module": current_module, "batch_id": batch_id})
        if missing:
            # 款号映射按店铺存，最常见的原因是「导到了别的店铺、建单却选了另一个店铺」，
            # 所以这里直接点出来哪个店铺有这些商品的映射
            placeholders = ",".join("?" for _ in missing[:50])
            others = {}
            for row in connection.execute(
                    f"SELECT shop_id, product_id FROM style_mappings WHERE product_id IN ({placeholders})",
                    missing[:50]):
                others.setdefault(row["shop_id"], 0)
                others[row["shop_id"]] += 1
            hint = ""
            if others:
                hint = "；但 " + "、".join(f"{shop}（{count} 个）" for shop, count in others.items()) \
                       + " 已有这些商品的映射，检查一下建单选的是不是对的那个店铺"
            message = "以下商品缺少款号映射，未创建任务：" + "、".join(missing[:10]) + hint
    engine.wake()
    return jsonify(created=created, duplicates=duplicates, missing=missing, message=message), 201 if created else 200


@bp.get("/api/tasks/<task_id>")
def task_detail(task_id):
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        record = task_brief(connection, row)
        record["assets"] = rows(connection.execute(
            "SELECT asset_type, source_level, reference, sha256, bytes, version, created_at FROM assets "
            "WHERE task_id=? ORDER BY rowid", (task_id,)))
        record["generations"] = rows(connection.execute(
            "SELECT * FROM generations WHERE task_id=? ORDER BY started_at DESC", (task_id,)))
        record["checks"] = rows(connection.execute(
            "SELECT * FROM checks WHERE task_id=? ORDER BY created_at DESC", (task_id,)))
        for check in record["checks"]:
            try:
                check["detail"] = json.loads(check.get("detail") or "{}")
            except (TypeError, ValueError):
                check["detail"] = {}
        record["publishes"] = rows(connection.execute(
            "SELECT * FROM publishes WHERE task_id=? ORDER BY created_at DESC", (task_id,)))
        record["events"] = rows(connection.execute(
            "SELECT * FROM task_events WHERE task_id=? ORDER BY created_at DESC LIMIT 60", (task_id,)))
        record["logs"] = rows(connection.execute(
            "SELECT channel, action, status, error_type, detail, created_at FROM execution_logs "
            "WHERE task_id=? ORDER BY created_at DESC LIMIT 60", (task_id,)))
        record["rpa"] = rows(connection.execute(
            "SELECT rpa_id, action, status, claimed_at, result, created_at FROM rpa_queue WHERE task_id=? "
            "ORDER BY created_at DESC", (task_id,)))
    return jsonify(task=record)


@bp.patch("/api/tasks/<task_id>")
def update_task(task_id):
    payload = json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        task = dict(row)
        if "title" in payload:
            title = str(payload["title"] or "")[:40]
            connection.execute("UPDATE tasks SET title=?, updated_at=? WHERE id=?", (title, db.now(), task_id))
        if "caption" in payload:
            # 光合正文上限 1000 字（图文没有独立标题，首句承担标题作用）
            caption = str(payload["caption"] or "")[:1000]
            connection.execute("UPDATE tasks SET caption=?, updated_at=? WHERE id=?", (caption, db.now(), task_id))
        if "tags" in payload:
            tags = payload["tags"]
            if isinstance(tags, str):
                tags = [tag.strip() for tag in re.split(r"[\s,#，]+", tags) if tag.strip()]
            if not isinstance(tags, list) or len(tags) > 6:
                return jsonify(error="标签最多 6 个。"), 400
            connection.execute("UPDATE tasks SET tags=?, updated_at=? WHERE id=?",
                               (json.dumps(tags[:6], ensure_ascii=False), db.now(), task_id))
        if "product_ids" in payload:
            linked = payload["product_ids"]
            if isinstance(linked, str):
                linked = [value for value in re.split(r"[\s,，]+", linked) if item_id(value)]
            if not isinstance(linked, list) or not 1 <= len(linked) <= 6:
                return jsonify(error="关联商品 1–6 个。"), 400
            connection.execute("UPDATE tasks SET product_ids=?, updated_at=? WHERE id=?",
                               (json.dumps(linked, ensure_ascii=False), db.now(), task_id))
        if "priority" in payload:
            priority = int(payload["priority"])
            connection.execute("UPDATE tasks SET priority=?, updated_at=? WHERE id=?", (priority, db.now(), task_id))
        if "status" in payload:
            target = payload["status"]
            if target not in const.STATUS_LABEL:
                return jsonify(error="目标状态无效。"), 400
            note = str(payload.get("note") or payload.get("notes") or "人工调整状态")
            if not engine.transition(connection, task, target, note=note):
                return jsonify(error=f"不允许从{const.STATUS_LABEL.get(task['status'])}流转到{const.STATUS_LABEL[target]}。"), 409
        task = dict(connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    engine.wake()
    return jsonify(ok=True, status=task["status"], status_label=const.STATUS_LABEL.get(task["status"]))


@bp.post("/api/tasks/<task_id>/collect")
def collect_materials(task_id):
    """手动触发一次浏览器采集（缺素材队列里的「重新采集」）。"""
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        try:
            config = json.loads(row["variant_config"] or "{}")
        except (TypeError, ValueError):
            config = {}
        config["collect_tries"] = 0
        connection.execute("UPDATE tasks SET variant_config=?, updated_at=? WHERE id=?",
                           (json.dumps(config, ensure_ascii=False), db.now(), task_id))
        rpa_id = engine.enqueue_collect_product(connection, task_id)
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message=f"已派浏览器采集商品 {row['product_id']} 的素材")


@bp.post("/api/tasks/<task_id>/content-publish")
def content_publish(task_id):
    """内容中心：让扩展把这条任务填充到光合发布页（dry_run 时只填充自检，不点发布）。"""
    payload = json_payload()
    do_submit = not bool(payload.get("dry_run"))
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id, error = engine.enqueue_content_publish(
            connection, task_id, do_submit, str(payload.get("declaration") or "含AI生成内容"),
            form=str(payload.get("form") or "image"), image_path=str(payload.get("image_path") or ""))
    if error:
        return jsonify(error=error), 409
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, dry_run=not do_submit,
                   message="已排队光合自检填充（不提交）" if not do_submit else "已排队光合发布")


@bp.post("/api/content/progress")
def content_progress():
    """执行端增量上报进度：卡住时也能看到停在哪一步（不依赖最终回执）。"""
    payload = json_payload(allow_any_origin=True)
    rpa_id = str(payload.get("rpa_id") or "")
    step = payload.get("step") or {}
    if not rpa_id or not isinstance(step, dict):
        return jsonify(error="缺少 rpa_id 或 step。"), 400
    with db.connect() as connection:
        row = connection.execute("SELECT result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        # 用一条条件 UPDATE 做「没有最终回执才写进度」：检查与写入在同一句 SQL 里，
        # 避免「读完 → 回执写入 → 进度又写回旧快照」把最终结果覆盖掉。
        snapshot = json.dumps({
            "state": "running",
            "progress": [{"name": str(item.get("name") or "")[:60], "ok": bool(item.get("ok")),
                          "detail": str(item.get("detail") or "")[:300], "at": db.now()}
                         for item in (payload.get("steps") or [])][-40:],
        }, ensure_ascii=False)
        updated = connection.execute(
            "UPDATE rpa_queue SET result=?, updated_at=? WHERE rpa_id=?"
            " AND COALESCE(json_extract(result, '$.message'), '') = ''",
            (snapshot, db.now(), rpa_id)).rowcount
    return jsonify(ok=True, accepted=bool(updated))


@bp.post("/api/content/probe-links")
def content_probe_links():
    """页面结构探针：导出链接/菜单/上传控件（定位千牛这类 SPA 的真实入口）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    url = str(payload.get("url") or "").strip()
    if not url.startswith("https://"):
        return jsonify(error="探测地址必须是 https 页面。"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        rpa_id = engine.enqueue_probe_links(connection, shop, url, str(payload.get("click_text") or ""),
                                            click_point=payload.get("click_point") or None,
                                            dump_rows=bool(payload.get("dump_rows")),
                                            dump_text=str(payload.get("dump_text") or ""),
                                            click_find=payload.get("click_find") or None,
                                            hover_text=str(payload.get("hover_text") or ""),
                                            then_click_text=str(payload.get("then_click_text") or ""))
    engine.wake()
    return jsonify(ok=True, probe_id=rpa_id,
                   message=f"已排队页面结构探针：{url[:90]}"
                           + (f"（悬停「{payload.get('hover_text')}」展开后再导出）"
                              if payload.get("hover_text") else "")
                           + (f"（点进「{payload.get('click_text')}」后再导出）" if payload.get("click_text") else "")
                           + (f"（点坐标 {payload['click_point']}）" if payload.get("click_point") else "")
                           + ("（导出表格行）" if payload.get("dump_rows") else "")
                           + (f"（导出「{payload['dump_text']}」容器 HTML）" if payload.get("dump_text") else ""))


@bp.post("/api/content/attach-video")
def content_attach_video():
    """主图视频直达：素材中心里给某个商品挂上本地成片（视频格 → 视频上传 → 本地上传 → 确认上传）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    product_id = str(payload.get("product_id") or "").strip()
    video_path = str(payload.get("video_path") or "").strip()
    if not product_id.isdigit():
        return jsonify(error="product_id 必须是数字商品 ID。"), 400
    if not video_path or not os.path.isfile(video_path):
        return jsonify(error=f"找不到视频文件：{video_path or '空'}"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        if payload.get("upload_first"):
            # 两段式：先把成片传进素材库（唯一文件名），完成后自动挂到商品视频位
            rpa_id, target, unique_name = engine.enqueue_basic_video_chain(
                connection, shop, product_id, video_path, task_id=str(payload.get("task_id") or ""))
            message = (f"已排队主图视频：商品 {product_id}｜先传素材库（{unique_name}），"
                       f"传完自动挂到商品视频位")
        else:
            rpa_id = engine.enqueue_attach_basic_video(
                connection, shop, product_id, video_path,
                task_id=str(payload.get("task_id") or ""),
                video_name=str(payload.get("video_name") or ""),
                skip_upload=bool(payload.get("skip_upload")),
                search_key=str(payload.get("search_key") or ""),
                pick_any=bool(payload.get("pick_any")),
                force=bool(payload.get("force")),
                inspect_only=bool(payload.get("inspect_only")),
                manual_capture=bool(payload.get("manual_capture")),
                protocol_direct=bool(payload.get("protocol_direct")))
            message = f"已排队主图视频直传：商品 {product_id} ← {os.path.basename(video_path)}"
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message=message)


_SETTLE_AT = {}


@bp.get("/api/flywheel")
def flywheel_status():
    shop = request.args.get("shop")
    t0 = time.monotonic()
    with db.connect() as connection:
        connected = time.monotonic()
        try:
            flywheel.validate_shop(connection, shop)
            # 执行记录的状态也跟着最新帖子状态重算（12-19 那批 93/93 发完了还挂在「需核对」）。
            # 每次打开页面都重算一遍是浪费：同一个店铺 60 秒内只算一次
            #（2026-12-23 用户反馈「图文飞轮加载时间有些长」）。
            last = _SETTLE_AT.get(shop, 0.0)
            settled = connected
            if time.monotonic() - last > 60:
                try:
                    if flywheel.settle(connection):
                        connection.commit()
                except (ValueError, KeyError, TypeError):
                    pass
                _SETTLE_AT[shop] = time.monotonic()
                settled = time.monotonic()
            payload = flywheel.status(connection, shop)
            done = time.monotonic()
            # 2026-12-24：slow.log 抓到过一次 31.73 秒的 /api/flywheel，光看总耗时不知道卡在哪
            # （连接等锁 / settle 写库 / status 组装）。慢的时候把这三段拆开记一笔。
            if done - t0 > 1.0:
                db.slow_note(
                    f"  ↳ flywheel 分段：连接等待 {connected - t0:.2f}s｜settle {settled - connected:.2f}s"
                    f"｜status 组装 {done - settled:.2f}s（店铺 {shop}）")
            return jsonify(payload)
        except ValueError as error:
            return jsonify(error=str(error)), 400


def _flywheel_upload(payload, key):
    """前端传上来的文件：{name, base64}；CSV 和 .xlsx 都走这一条。"""
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("上传格式不正确：需要 {name, base64}")
    name = str(value.get("name") or "").strip()[:120] or "上传文件"
    text = value.get("base64")
    if not isinstance(text, str) or not text:
        raise ValueError(f"{name} 内容为空")
    if len(text) > 5 * 1024 * 1024:
        raise ValueError(f"{name} 太大（上限约 3 MB），请只保留商品 ID 和匹配所需列")
    try:
        return base64.b64decode(text, validate=True), name
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"{name} 上传内容解码失败") from error


def _flywheel_gmv_days(payload, tagged):
    if not tagged:
        return None
    days = payload.get("gmv_days", 1)
    if type(days) is not int or days not in (1, 7):
        raise ValueError("GMV 范围请选择单日或近 7 天")
    return days


def _flywheel_gmv(payload, connection, shop, day, scope, *, tagged_days=None):
    """读取商品 GMV，标签排期支持合并窗口内的逐日文件。"""
    days = tagged_days or flywheel.gmv_options(connection)["days"]
    upload = _flywheel_upload(payload, "gmv_file")
    text = payload.get("gmv_csv")
    uploaded = None
    if upload:
        uploaded = flywheel_inputs.read_gmv_bytes(upload[0], upload[1], day=day, days=days, shop=shop, **scope)
    elif isinstance(text, str) and text.strip():
        uploaded = flywheel_inputs.read_gmv_document(text, day=day, days=days, shop=shop, **scope)
    if tagged_days is not None:
        documents = {stats_day or day: products for stats_day, products in (uploaded or [])}
        end = datetime.fromisoformat(day).date()
        for offset in range(days):
            stats_day = (end - timedelta(days=offset)).isoformat()
            if stats_day in documents:
                continue
            path, _ = flywheel_inputs.daily_paths(db.DATA / "flywheel", shop, stats_day)
            if path.exists():
                for _, products in flywheel_inputs.read_gmv_file(path, day=stats_day, shop=shop, **scope):
                    documents[stats_day] = products
        return list(documents.items())
    if uploaded is not None:
        return uploaded
    gmv_path, _ = flywheel_inputs.daily_paths(db.DATA / "flywheel", shop, day)
    if not gmv_path.exists():
        available, _ = flywheel.window_totals(connection, shop, day)
        if available:
            return []
        raise ValueError("需要 GMV 文件：选一个 CSV 或 .xlsx 上传，或放到 data/flywheel/<店铺>/<日期>/ 下")
    return flywheel_inputs.read_gmv_file(gmv_path, day=day, days=days, shop=shop, **scope)


def _flywheel_slots(payload, shop, day, scope, category_text=None):
    """坑位快照：优先用上传的文件（CSV/xlsx），其次读当天目录的 slots.csv。"""
    upload = _flywheel_upload(payload, "slots_file")
    if upload:
        return flywheel_inputs.read_slots_bytes(upload[0], upload[1], day=day, shop=shop, **scope)
    text = payload.get("slots_csv")
    if isinstance(text, str) and text.strip():
        return flywheel_inputs.read_slots(text, day=day, shop=shop, **scope)
    category_slots = {}
    # 2026-12-22：这里原来用 read_categories(category_text)（只算带标签的），
    # 手工上传的表标签一列全 0（比如文件名没带分类前缀）时会被当成「没有分类」→ 坑位一个都不读，
    # 预览只显示「缺坑位数据 N 个」，看不出是为什么。改成 include_all=True：有没有标签都读坑位。
    if category_text is not None and flywheel_inputs.read_categories(category_text, include_all=True):
        category_slots = flywheel_inputs.read_slots(category_text, day=day, shop=shop, allow_same_slots=True, **scope)
    _, slot_path = flywheel_inputs.daily_paths(db.DATA / "flywheel", shop, day)
    if not slot_path.exists():
        if category_text is not None:
            return category_slots
        raise ValueError("还没有坑位快照：点「拉坑位快照」让扩展读，或上传 slots.csv")
    return {**category_slots, **flywheel_inputs.read_slots_file(slot_path, day=day, shop=shop, **scope)}


def _flywheel_category_text(payload, shop, day):
    upload = _flywheel_upload(payload, "categories_file")
    if upload:
        data, name = upload
        # 2026-12-22：素材中心「导出数据」拿到的「高价值-搜推素材数据经营数据_….csv」不是中台格式，
        # 原来传上去直接报「缺少列：搜推高价值」。这里认出来就自动转成分类快照表
        # （文件名前缀决定标签、商品素材坑位 已用/上限 → 空余坑位）。xlsx 导出也能读。
        text = flywheel_inputs.categories_text_from_bytes(data, name)
        return flywheel_inputs.coerce_categories_text(text, file_name=name)
    path = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, day)
    if path.exists():
        return path.read_text(encoding="utf-8-sig")
    # 2026-12-22：素材中心被限流、手上也没有快照时，直接吃本地的「导出数据」表（不联网）：
    # Downloads 里最新的「…搜推素材数据经营数据…」会自动转成当天快照，不用再手工上传。
    try:
        adopted = flywheel.adopt_local_export(shop, day)
    except (ValueError, OSError):
        adopted = {}
    if adopted.get("text"):
        return adopted["text"]
    if payload.get("gmv_day") is not None:
        raise ValueError("请先拉取素材中心分类，或上传商品分类 CSV")
    return None


@bp.post("/api/flywheel/categories")
def flywheel_categories():
    payload = json_payload()
    shop = payload.get("shop")
    with db.connect() as connection:
        try:
            scope = flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            if day != flywheel.business_day():
                raise ValueError("素材中心只能读取当前分类快照")
            # 一次几十个素材中心请求，当天拉一次就够；连点会把千牛打到「访问太频繁」（2026-12-21 中招）
            snapshot = flywheel.category_snapshot(shop, day)
            if snapshot.get("blocked_minutes"):
                raise ValueError(
                    f"上一次拉取失败（{snapshot.get('blocked_reason') or '被限流'}），"
                    f"请至少等待 {snapshot['blocked_minutes']} 分钟，"
                    "并确认千牛已恢复访问。现有坑位可用本地导出表核对。")
            if snapshot["exists"] and snapshot["cooldown_minutes"] and not payload.get("force"):
                raise ValueError(
                    f"今天 {snapshot['pulled_at'][11:]} 刚拉过（{snapshot['rows']} 个商品），"
                    f"请使用当前快照，或在 {snapshot['cooldown_minutes']} 分钟后再拉。")
            # mode: gmv（默认，四分类 + GMV 达标补充）/ ids（只按 GMV 达标读，省 44 个请求）
            mode = str(payload.get("mode") or "gmv")
            if mode not in ("gmv", "ids"):
                mode = "gmv"
            product_ids = []
            threshold = ""
            if mode in ("gmv", "ids"):
                # 只查「窗口内 GMV 达标」的商品：整表 807 页会在第 108 页被千牛打断，
                # 而 GMV 达标的只有几百个 → 10 个/请求，几十个请求就够。
                # GMV 由调度循环（engine.tick）在后台从生意参谋同步，不再在这个请求里读共享盘。
                product_ids, threshold = flywheel.gmv_pool_ids(
                    connection, shop, day,
                    gmv_day=payload.get("gmv_day") or None,
                    gmv_days=payload.get("gmv_days") or 7,
                    min_gmv=payload.get("min_gmv"))
                if not product_ids:
                    raise ValueError(f"窗口里没有 GMV 超过 {threshold} 元的商品，没东西可拉")
            rpa_id = engine.enqueue_flywheel_categories(connection, shop, day, **scope, automatic=False,
                                                        product_ids=product_ids, mode=mode)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    if product_ids:
        batches = (len(product_ids) + 9) // 10
        if mode == "ids":
            message = (f"已排队读取分类快照（省电模式）：只按 GMV 超过 {threshold} 元的 "
                       f"{len(product_ids)} 个商品读标签和坑位（{batches} 个请求 / 约 1~2 分钟）；"
                       f"跳过四分类筛选，所以「重点待新增精选素材」这个标签拿不到")
        else:
            message = (f"已排队读取分类快照：四个分类筛选（约 44 个请求）"
                       f" + {len(product_ids)} 个 GMV 超过 {threshold} 元商品的补充（{batches} 个请求）"
                       f"，合计约 {44 + batches} 个请求 / 2~3 分钟")
    else:
        message = "已排队读取素材中心的四类商品"
    return jsonify(ok=True, rpa_id=rpa_id, message=message,
                   products=len(product_ids), threshold=str(threshold) if threshold != "" else "")


@bp.post("/api/flywheel/export")
def flywheel_export():
    """素材中心「导出数据」：扩展调 download.task.create/status（5 张表），中台下载落盘合并。

    2026-12-23 抓包确认：这两个接口跟会被限流的 item.list 不是一回事。
    """
    payload = json_payload()
    shop = payload.get("shop")
    with db.connect() as connection:
        try:
            scope = flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            if day != flywheel.business_day():
                raise ValueError("素材中心只能导出当前业务日的分类快照")
            rpa_id = engine.enqueue_flywheel_export(connection, shop, day, **scope)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id,
                   message="已排队导出素材中心 5 张表（高价值/优选/重点/超级新品/全量），"
                           "每张约 1 分钟（全量最慢），完成后自动合并成当天分类快照")


@bp.get("/api/flywheel/categories/<rpa_id>")
def flywheel_categories_result(rpa_id):
    shop = request.args.get("shop")
    with db.connect() as connection:
        row = connection.execute("SELECT status,result FROM rpa_queue WHERE shop_id=? AND rpa_id=?"
                                 " AND action IN ('flywheel_categories','flywheel_export')",
                                 (shop, rpa_id)).fetchone()
    if not row:
        return jsonify(error="找不到分类读取任务"), 404
    receipt = json.loads(row["result"])
    return jsonify(status=row["status"], message=receipt.get("message"), counts=receipt.get("counts"))


@bp.post("/api/flywheel/slot-preview")
def flywheel_slot_preview():
    """核对已有坑位数据，不拉素材中心、不创建排期。"""
    payload = json_payload()
    shop = payload.get("shop")
    with db.connect() as connection:
        try:
            scope = flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            upload = _flywheel_upload(payload, "categories_file")
            if upload:
                data, source = upload
                category_text = flywheel_inputs.coerce_categories_text(
                    flywheel_inputs.categories_text_from_bytes(data, source), file_name=source)
                slots = flywheel_inputs.read_slots(category_text, day=day, shop=shop,
                                                   allow_same_slots=True, **scope)
            else:
                category_path = flywheel_inputs.categories_path(db.DATA / "flywheel", shop, day)
                _, slot_path = flywheel_inputs.daily_paths(db.DATA / "flywheel", shop, day)
                if category_path.is_file():
                    source = f"{day} 分类和坑位快照"
                    slots = flywheel_inputs.read_slots(category_path.read_text(encoding="utf-8-sig"),
                                                       day=day, shop=shop, allow_same_slots=True, **scope)
                elif slot_path.is_file():
                    source = f"{day} 坑位快照"
                    slots = flywheel_inputs.read_slots_file(slot_path, day=day, shop=shop, **scope)
                else:
                    raise ValueError("暂无坑位快照，请选择素材中心导出的原始 XLSX 或 CSV")
            if not slots:
                raise ValueError("表里没有商品坑位数据")
        except (ValueError, OSError) as error:
            return jsonify(error=str(error)), 400
    return jsonify(source=source, total_available=sum(slots.values()),
                   full_products=sum(count == 0 for count in slots.values()),
                   products=[{"product_id": product_id, "available": available}
                             for product_id, available in slots.items()])


@bp.post("/api/flywheel/plan")
@bp.post("/api/flywheel/start")
def flywheel_plan():
    payload = json_payload()
    shop = payload.get("shop")
    starting = request.path.endswith("/start")
    with db.connect() as connection:
        try:
            scope = flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            category_text = _flywheel_category_text(payload, shop, day)
            tagged = category_text is not None
            # 候选池：不带 category_labels = 老口径（带四个分类标签的）；「全量」= 全店商品
            categories = (flywheel.pool_of(category_text, payload.get("category_labels"))
                          if tagged else None)
            gmv_day = flywheel.validate_day(payload.get("gmv_day") or day) if tagged else day
            gmv_days = _flywheel_gmv_days(payload, tagged)
            gmv = _flywheel_gmv(payload, connection, shop, gmv_day, scope, tagged_days=gmv_days)
            slots = _flywheel_slots(payload, shop, day, scope, category_text)
            if not starting:
                return jsonify(flywheel.make_plan(connection, shop, day, gmv, slots,
                                                   categories=categories, gmv_day=gmv_day, gmv_days=gmv_days or 1))
            plan_id = payload.get("plan_id")
            if not isinstance(plan_id, str) or not re.fullmatch(r"[a-f0-9]{64}", plan_id):
                raise ValueError("请先预览排期再启动")
            selected = payload.get("selected_product_ids")
            if "gmv_days" in payload and not selected:
                raise ValueError("请至少勾选一个商品")
            result = flywheel.queue_day(connection, shop, day, gmv, slots, expected_plan=plan_id,
                                        categories=categories, gmv_day=gmv_day, gmv_days=gmv_days or 1,
                                        selected_product_ids=selected)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    if result is None:
        return jsonify(error="排期数据已变化，请重新预览并勾选商品"), 409
    engine.wake()
    return jsonify(result)


@bp.post("/api/flywheel/policy")
def flywheel_policy():
    payload = json_payload()
    shop = payload.get("shop")
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            result = {}
            # 2026-12-24：自动排期的时刻让运营自己在页面上定（原来写死 19 点）
            if "hour" in payload:
                result.update(flywheel.set_auto_hour(connection, payload.get("hour")))
            if "auto" in payload:
                result.update(flywheel.set_auto(connection, shop, payload.get("auto")))
            result.setdefault("policy", {"auto": bool(payload.get("auto")),
                                         "hour": flywheel.auto_hour(connection)})
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(result)


@bp.post("/api/flywheel/slots")
def flywheel_slots():
    """让扩展读取搜推坑位，回执保存为当天 slots.csv。"""
    payload = json_payload()
    shop = payload.get("shop")
    with db.connect() as connection:
        try:
            scope = flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            category_text = _flywheel_category_text(payload, shop, day)
            tagged = category_text is not None
            categories = flywheel_inputs.read_categories(category_text) if tagged else None
            gmv_day = flywheel.validate_day(payload.get("gmv_day") or day) if tagged else day
            gmv_days = _flywheel_gmv_days(payload, tagged)
            gmv = _flywheel_gmv(payload, connection, shop, gmv_day, scope, tagged_days=gmv_days)
            product_ids, total = flywheel.slot_candidates(connection, shop, day, gmv,
                                                         categories=categories, gmv_day=gmv_day,
                                                         gmv_days=gmv_days or 1)
            if not product_ids:
                raise ValueError("没有匹配到 GMV 达标的候选商品，请核对统计日和分类快照")
            rpa_id = engine.enqueue_flywheel_slots(connection, shop, product_ids, day)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, day=day, products=len(product_ids), candidates=total,
                   message=f"已排队读取 {len(product_ids)} 个商品的坑位快照（GMV 达标的共 {total} 个）")


@bp.get("/api/video-flywheel")
def video_flywheel_status():
    """视频飞轮看板：策略 + 今天跑没跑 + 最近处理过的文件。"""
    shop = request.args.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return jsonify(video_flywheel.status(connection, shop))


@bp.post("/api/video-flywheel/policy")
def video_flywheel_policy():
    """改视频飞轮设置：{shop, auto?, dry_run?, at_time?, lookback_days?, dirs?}"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            result = video_flywheel.set_policy(connection, shop, payload)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, policy=result)


@bp.post("/api/video-flywheel/plan")
def video_flywheel_plan():
    """只算不发：扫目录、认款号、按 7 日 GMV 定商品，返回每个视频的判定。

    body: {shop?, day?, lookback_days?, dirs?}
    """
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            result = video_flywheel.plan(
                connection, shop, day,
                lookback_days=payload.get("lookback_days"),
                dirs=payload.get("dirs"),
                rescan=True)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.post("/api/video-flywheel/run")
def video_flywheel_run():
    """手动跑一次：登记进视频仓库并排队发光合（dry_run=true 时只填不发）。

    body: {shop?, day?, dry_run?, lookback_days?, dirs?, paths?}
    paths 只发这几个文件（页面勾选后传），不传就是能发的全发。
    """
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    dry_run = payload.get("dry_run")
    paths = payload.get("paths")
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            day = flywheel.validate_day(payload.get("day") or flywheel.business_day())
            if dry_run is None:
                dry_run = video_flywheel.policy(connection, shop)["dry_run"]
            result = video_flywheel.run(
                connection, shop, day, dry_run=bool(dry_run),
                lookback_days=payload.get("lookback_days"),
                dirs=payload.get("dirs"),
                rescan=bool(payload.get("rescan")),
                paths=paths if isinstance(paths, list) else None)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/video-flywheel/rewrite")
def video_flywheel_rewrite():
    """按商品标题重写被文案检查拦下的视频文案。body: {shop?, paths?}"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    paths = payload.get("paths")
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            result = video_flywheel.rewrite_copy(
                connection, shop, paths if isinstance(paths, list) else None)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.post("/api/video-flywheel/catalog")
def video_flywheel_catalog():
    """把款号目录（聚水潭商品资料 + 生意参谋商品表）同步一次。

    body: {shop?}
    """
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        try:
            flywheel.validate_shop(connection, shop)
            result = video_flywheel.sync_catalog(connection, shop, force=True)
            catalog = video_flywheel.status(connection, shop)["catalog"]
        except ValueError as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, catalog=result, status=catalog)


@bp.post("/api/buyershow/start")
def buyershow_start():
    """开一批买家秀：中台直接调平台后端出图（不经过浏览器）。

    body: {products:[{product_id, image, count?}], counts?{商品ID:篇数}, count?, style?, ...}
    counts 可以不传（所有商品用 count 这个默认套数）；传了就是不同商品不同套数。
    """
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    products = payload.get("products") or []
    if not isinstance(products, list) or not products:
        return jsonify(error="products 至少要有一项：{product_id, image}。"), 400
    counts = payload.get("counts")
    if counts is not None and not isinstance(counts, (dict, list)):
        return jsonify(error="counts 必须是 {商品ID: 篇数} 或 [{product_id, count}]。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.create_run(
                connection, shop, products,
                count=int(payload.get("count") or 4),
                style=str(payload.get("style") or "model"),
                publish_mode=str(payload.get("publish_mode") or "review"),
                prompts=payload.get("prompts") or [],
                mode=str(payload.get("mode") or "free"),
                counts=counts)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.get("/api/buyershow/state")
def buyershow_state():
    run_id = str(request.args.get("run_id") or "")
    with db.connect() as connection:
        if not run_id:
            rows = [dict(row) for row in connection.execute(
                "SELECT run_id, status, mode, style, publish_mode, count, counts, points, provider,"
                " product_ids, created_at, updated_at FROM buyershow_runs"
                " ORDER BY created_at DESC LIMIT 20")]
            return jsonify(ok=True, runs=rows)
        state = buyershow.run_state(connection, run_id)
    if state is None:
        return jsonify(error="批次不存在。"), 404
    return jsonify(ok=True, **state)


@bp.get("/api/buyershow/provider")
def buyershow_provider_get():
    with db.connect() as connection:
        provider = buyershow.provider_of(connection)
        unit = 0 if provider == "jimeng" else int(
            db.get_setting(connection, "buyershow_unit_points", 4) or 4)
        balance = int(db.get_setting(connection, "buyershow_balance", 0) or 0)
    return jsonify(ok=True, provider=provider, unit_points=unit, balance=balance)


@bp.post("/api/buyershow/provider")
def buyershow_provider_set():
    payload = json_payload()
    provider = str(payload.get("provider") or "").strip().lower()
    if provider not in ("platform", "jimeng"):
        return jsonify(error="provider 只能是 platform 或 jimeng。"), 400
    with db.connect() as connection:
        db.set_setting(connection, "buyershow_provider", provider)
    return jsonify(ok=True, provider=provider)


@bp.get("/api/buyershow/gen")
def buyershow_gen_get():
    """即梦生图参数（模型/画幅/清晰度/风格补充词）+ 可选项。"""
    with db.connect() as connection:
        gen = buyershow.gen_settings(connection)
    return jsonify(ok=True, **gen,
                   models=[{"value": value, "label": label} for value, label in buyershow.JIMENG_MODELS],
                   ratios=buyershow.GEN_RATIOS, resolutions=buyershow.GEN_RESOLUTIONS)


@bp.post("/api/buyershow/gen")
def buyershow_gen_set():
    payload = json_payload()
    known = {value for value, _label in buyershow.JIMENG_MODELS}
    updates = {}
    if "model" in payload:
        model = str(payload.get("model") or "").strip()
        if model not in known:
            return jsonify(error="模型不在可选列表里。"), 400
        updates["buyershow_jimeng_model"] = model
    if "ratio" in payload:
        ratio = str(payload.get("ratio") or "").strip()
        if ratio not in buyershow.GEN_RATIOS:
            return jsonify(error=f"画幅只能是 {'/'.join(buyershow.GEN_RATIOS)}。"), 400
        updates["buyershow_gen_ratio"] = ratio
    if "resolution" in payload:
        resolution = str(payload.get("resolution") or "").strip()
        if resolution not in buyershow.GEN_RESOLUTIONS:
            return jsonify(error=f"清晰度只能是 {'/'.join(buyershow.GEN_RESOLUTIONS)}。"), 400
        updates["buyershow_gen_resolution"] = resolution
    if "style_extra" in payload:
        updates["buyershow_style_extra"] = str(payload.get("style_extra") or "").strip()[:200]
    with db.connect() as connection:
        for key, value in updates.items():
            db.set_setting(connection, key, value)
        gen = buyershow.gen_settings(connection)
    return jsonify(ok=True, **gen)


@bp.route("/api/buyershow/image", methods=["GET", "OPTIONS"])
def buyershow_image():
    """同源图片代理：页面 CSP 只允许 'self'，外域图会被拦。

    扩展在 qn.taobao.com（公网 HTTPS）页面里 fetch 这个地址属于「公网访问本地网络」，
    所以 GET / OPTIONS 都要带 CORS + Private Network Access 头，否则被浏览器掐掉。
    """
    if request.method == "OPTIONS":
        return _allow_local_fetch(jsonify(ok=True))
    return _allow_local_fetch(_buyershow_image_response())


def _buyershow_image_response():
    key = str(request.args.get("key") or "").strip()
    if key.startswith("local:"):
        relative = key.split(":", 1)[1]
        # 文件名可能带中文（补下载的视频/封面就是中文名），所以只挡路径穿越与非文件名字符
        if (".." in relative or len(relative) < 4 or len(relative) > 300
                or re.search(r'[<>:"|?*\x00-\x1f]', relative)):
            return jsonify(error="key 不合法。"), 400
        target = (flow.ROOT / relative).resolve()
        if not str(target).startswith(str((flow.ROOT / "data").resolve())):
            return jsonify(error="key 越界。"), 400
        if not target.is_file():
            return jsonify(error="图片不存在。"), 404
        suffix = target.suffix.lower()
        mimetype = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg", ".mp4": "video/mp4", ".webm": "video/webm",
                    ".mov": "video/quicktime"}.get(suffix, "application/octet-stream")
        if suffix in (".mp4", ".webm", ".mov"):
            # 视频要支持 Range，否则浏览器 <video> 不能拖进度、有的连播都不给
            return _range_file_response(target, mimetype)
        if request.args.get("thumb"):
            return _thumb_response(target)
        response = Response(target.read_bytes(), mimetype=mimetype)
        response.headers["Cache-Control"] = "private, max-age=3600"
        return response
    if not re.fullmatch(r"[A-Za-z0-9._/\-]{4,200}", key):
        return jsonify(error="key 不合法。"), 400
    with db.connect() as connection:
        origin = str(db.get_setting(connection, "buyershow_origin", "") or buyershow_client.DEFAULT_ORIGIN)
        token = str(db.get_setting(connection, "buyershow_token", "") or "")
    if not token:
        return jsonify(error="还没有平台 token。"), 409
    try:
        data = buyershow_client.image_bytes(origin.rstrip("/"), key)
    except buyershow_client.PlatformError as error:
        return jsonify(error=str(error)[:200]), 502
    mimetype = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    response = Response(data, mimetype=mimetype)
    response.headers["Cache-Control"] = "private, max-age=3600"
    return response


def _thumb_response(path, max_side=360, quality=82):
    """返回缩略图（同一文件按 mtime 缓存），用于视频仓库封面这类 6MB 原图场景。"""
    import hashlib

    cache_dir = flow.ROOT / "data" / "tmp" / "thumbs"
    key = hashlib.sha1(f"{path}|{path.stat().st_mtime_ns}|{max_side}".encode("utf-8")).hexdigest()
    cached = cache_dir / f"{key}.jpg"
    if not cached.is_file():
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image

            with Image.open(path) as image:
                image = image.convert("RGB")
                image.thumbnail((max_side, max_side))
                image.save(cached, "JPEG", quality=quality, optimize=True)
        except Exception:  # noqa: BLE001
            return Response(path.read_bytes(), mimetype="image/jpeg")
    response = Response(cached.read_bytes(), mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


def _range_file_response(path, mimetype):
    """按 Range 请求返回 206（视频播放/拖动进度条必需），没有 Range 就整段返回。"""
    size = path.stat().st_size
    header = str(request.headers.get("Range") or "").strip()
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header) if header else None
    if not match:
        response = Response(path.read_bytes(), mimetype=mimetype)
        response.headers["Accept-Ranges"] = "bytes"
        response.headers["Content-Length"] = str(size)
        return response
    start_text, end_text = match.group(1), match.group(2)
    if start_text:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    else:  # bytes=-N 表示最后 N 字节
        length = int(end_text or 0)
        start = max(0, size - length)
        end = size - 1
    if start >= size:
        return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
    end = min(end, size - 1)
    with path.open("rb") as handle:
        handle.seek(start)
        chunk = handle.read(end - start + 1)
    response = Response(chunk, status=206, mimetype=mimetype)
    response.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Length"] = str(len(chunk))
    return response


def _allow_local_fetch(response):
    """允许千牛页面（公网 HTTPS）跨域拉 127.0.0.1 的图片/视频字节。

    也兼容「(response, status)」这种元组返回，避免把元组当 Response 用。
    """
    if isinstance(response, tuple):
        head, *rest = response
        _allow_local_fetch(head)
        return (head, *rest)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    response.headers["Access-Control-Allow-Headers"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    return response


@bp.get("/api/videos")
def videos_list():
    """视频仓库：所有生成的短视频 + 三个坑位的发布状态。"""
    from . import videos as videos_module
    with db.connect() as connection:
        videos_module.sync_from_posts(connection)
        videos_module.backfill_work_ids(connection)
        batch_id = str(request.args.get("batch_id") or "").strip()
        items = videos_module.list_videos(
            connection, int(request.args.get("limit") or 200), batch_id=batch_id or None)
        batches = videos_module.list_batches(connection)
        unbatched = videos_module.unbatched_summary(connection)
        rejected = videos_module.guanghe_rejected_works(connection)
    return jsonify(ok=True, videos=items, targets=[
        {"key": key, "label": videos_module.TARGET_LABEL[key],
         "supported": videos_module.TARGET_SUPPORTED[key]} for key in videos_module.TARGETS],
        batches=batches, unbatched=unbatched, batch_id=batch_id,
        rejected_count=len(rejected))


@bp.post("/api/videos/local/match")
def videos_local_match():
    """按文件名里的**款号**匹配商品 ID（读 style_mappings）。

    body: {names: [...], shop?}
    唯一命中直接给建议；一对多按近 7 日 GMV 最高给建议（有正向 GMV 才自动填），
    候选明细一并返回，前端下拉可改选。
    """
    from . import videos as videos_module

    payload = json_payload()
    names = [str(item or "") for item in (payload.get("names") or [])][:500]
    if not names:
        return jsonify(error="names 至少要给一个文件名。"), 400

    with db.connect() as connection:
        results = videos_module.match_local_names(
            connection, names, shop_id=str(payload.get("shop") or ""),
            day=str(payload.get("day") or ""))
    engine.wake()
    return jsonify(ok=True, results=results)


@bp.post("/api/videos/local/import")
def videos_local_import():
    """把本地一批视频登记进视频仓库。body: {items:[{path, product_id?}], shop?, title?, caption?}

    product_id 由前端从文件名解析（解析不到必须手填）；没有商品 ID 的会被跳过并给出原因。
    """
    from . import videos as videos_module

    payload = json_payload()
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return jsonify(error="items 至少要有一条 {path, product_id}。"), 400
    with db.connect() as connection:
        result = videos_module.import_local(
            connection, items, shop_id=str(payload.get("shop") or ""),
            default_title=str(payload.get("title") or ""),
            default_caption=str(payload.get("caption") or ""),
            source=str(payload.get("source") or "local_import"),
            batch_id=str(payload.get("batch_id") or ""),
            batch_name=str(payload.get("batch_name") or ""))
    return jsonify(ok=True, **result)


@bp.post("/api/videos/publish")
def videos_publish():
    """一键发布：body = {video_id, targets: ["main","soutui","guanghe"], link_product_id, dry_run}"""
    from . import videos as videos_module
    payload = json_payload()
    video_id = str(payload.get("video_id") or "")
    targets = payload.get("targets")
    if not video_id or not isinstance(targets, list) or not targets:
        return jsonify(error="需要 video_id 和 targets（坑位数组）。"), 400
    with db.connect() as connection:
        try:
            result = videos_module.publish(
                connection, video_id, targets,
                link_product_id=str(payload.get("link_product_id") or ""),
                dry_run=bool(payload.get("dry_run")))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/videos/targets/reset")
def videos_reset_target():
    """运营核实「这条其实没发出去」后，把坑位退回可重试（2026-12-24）。

    待核对（review）状态不在可重试名单里，页面上勾选框是灰的 —— 这个接口就是那个出口。
    body = {video_id, target, note?}
    """
    from . import videos as videos_module
    payload = json_payload()
    with db.connect() as connection:
        try:
            result = videos_module.reset_target(
                connection, str(payload.get("video_id") or ""),
                str(payload.get("target") or ""), note=str(payload.get("note") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, message="已退回可发布状态，重新勾选后点「一键发布勾选的坑位」",
                   **result)


@bp.post("/api/videos/rewrite-copy")
def videos_rewrite_copy():
    """视频仓库：按商品标题重写「文案和商品不符」被拦下的文案。

    2026-12-24 用户反馈：那一列提示「可以点『按商品标题重写文案』修正」，但按钮只有
    视频飞轮页（预览之后）才有。这里补上视频仓库这条路的入口。
    body = {shop?, paths?: [...]}；不给 paths 就把还在被拦的全重写。
    """
    from . import videos as videos_module
    payload = json_payload()
    paths = payload.get("paths")
    with db.connect() as connection:
        try:
            result = videos_module.rewrite_blocked_copy(
                connection, shop_id=str(payload.get("shop") or ""),
                paths=paths if isinstance(paths, list) else None)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    message = (f"已重写 {result['count']} 条文案，可以重新勾选发布"
               if result["count"] else "没有需要重写的文案（或都被拦在别的原因上）")
    if result["skipped"]:
        message += f"；跳过 {len(result['skipped'])} 条（{result['skipped'][0]['reason']}）"
    return jsonify(ok=True, message=message, **result)


# --------------------------------------------------------------- 生图实验台（新「买家秀」）
@bp.get("/api/image-lab/refs")
def image_lab_refs():
    """这个商品有哪些主图可以当参考图，以及「白底/平铺/正面全身」的推荐排序。"""
    from . import image_clean
    from . import image_lab
    product_id = request.args.get("product_id", "").strip()
    shop = request.args.get("shop", "")
    if not product_id.isdigit():
        return jsonify(error="product_id 必须是数字商品 ID。"), 400
    refs = image_lab.refs_for_product(product_id, shop)
    for row in refs:
        row["thumb"] = ("/api/materials/local/thumb?path=" + quote(row["path"])
                        if row.get("path") else "")
        row["full"] = ("/api/materials/local/file?path=" + quote(row["path"])
                       if row.get("path") else "")
    ranked = image_clean.rank_references([row["path"] for row in refs if row.get("path")])
    by_path = {str(item["path"]): item for item in ranked}
    # 推荐 = 评分最高且可用的那张（不是「第一张能用的」：白底图经常排在最后）
    usable = [item for item in ranked if (item.get("score") or -1) > 0]
    suggested = str(usable[0]["path"]) if usable else ""
    for row in refs:
        info = by_path.get(str(row.get("path") or "")) or {}
        row["score"] = info.get("score")
        row["why"] = info.get("why")
        row["usable"] = bool((info.get("score") or -1) > 0)
        row["suggested"] = bool(suggested and str(row.get("path") or "") == suggested)
    return jsonify(ok=True, product_id=product_id, refs=refs, suggested=suggested,
                   face_modes=[{"code": code, "label": image_lab.FACE_MODE_LABEL[code]}
                               for code in image_lab.FACE_MODES],
                   strategies=[{"code": code, "label": image_lab.STRATEGY_LABEL[code]}
                               for code in image_lab.STRATEGIES])


@bp.post("/api/image-lab/start")
def image_lab_start():
    """开一组（或一批）买家秀出图。

    body: {product_ids:["id", ...] 或 product_id:"id1 id2 id3", strategies, count, refs,
           title, face_mode, dry_run, auto_collect, collect_wait}
    一个商品 × 一个策略 = 一条 run；多个商品可以用空格/逗号/换行一次粘贴。
    auto_collect（默认开）：缺主图的商品先自动派一条采集任务再开跑。
    """
    from . import image_lab
    payload = json_payload()
    with db.connect() as connection:
        try:
            result = image_lab.start(
                connection,
                shop_id=str(payload.get("shop") or const.DEFAULT_SHOP),
                product_id=str(payload.get("product_id") or "").strip(),
                product_ids=payload.get("product_ids"),
                strategies=payload.get("strategies") or ["face"],
                count=int(payload.get("count") or 1),
                refs=payload.get("refs") or {},
                title=str(payload.get("title") or ""),
                face_mode=str(payload.get("face_mode") or "face"),
                dry_run=bool(payload.get("dry_run")),
                auto_collect=bool(payload.get("auto_collect", True)),
                collect_wait=float(payload.get("collect_wait") or 0))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.post("/api/image-lab/collect")
def image_lab_collect():
    """给买家秀补主图：按商品 ID 派扩展采集任务（h5api，不开标签页），可等待落图。

    body: {product_ids 或 product_id, shop, wait}  wait=0 表示只排队不等待。
    """
    from . import image_lab
    payload = json_payload()
    shop = str(payload.get("shop") or const.DEFAULT_SHOP)
    targets = image_lab.parse_product_ids(payload.get("product_ids") or payload.get("product_id") or "")
    if not targets:
        return jsonify(error="没有可用的商品 ID。"), 400
    wait = float(payload.get("wait") or 0)
    with db.connect() as connection:
        ready = image_lab._auto_collect_missing(connection, targets, shop, {}, wait)
    return jsonify(ok=True, shop=shop, items=[
        {"product_id": product, "state": ready.get(product, 'pending'),
         "refs": len(image_lab._usable_refs(product, shop))}
        for product in targets])


@bp.get("/api/image-lab/runs")
def image_lab_runs():
    from . import image_lab
    limit = int(request.args.get("limit") or 20)
    with db.connect() as connection:
        runs = image_lab.list_runs(connection, limit=limit)
    return jsonify(ok=True, runs=runs, canvas=image_lab.canvas_info())


@bp.get("/api/image-lab/run/<run_id>")
def image_lab_run(run_id):
    from . import image_lab
    with db.connect() as connection:
        run = image_lab.get_run(connection, run_id)
    if run is None:
        return jsonify(error="没有这条实验记录。"), 404
    return jsonify(ok=True, run=run)


@bp.post("/api/image-lab/stop")
def image_lab_stop():
    from . import image_lab
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return jsonify(error="需要 run_id。"), 400
    with db.connect() as connection:
        result = image_lab.stop_run(connection, run_id)
    return jsonify(ok=True, **result)


@bp.get("/api/image-lab/zip/<run_id>")
def image_lab_zip(run_id):
    """把一条实验记录的图打成 zip 下载（含两步走的中间产物）。"""
    from . import image_lab
    with db.connect() as connection:
        run = image_lab.get_run(connection, str(run_id))
    if run is None:
        return jsonify(error="没有这条实验记录。"), 404
    files, names = [], []
    for index, item in enumerate(run.get("images") or [], 1):
        path = Path(str(item.get("path") or ""))
        if path.is_file():
            files.append(path)
            names.append(f"{run['strategy']}-p{index}-{path.name}")
    for post in run.get("posts") or []:
        raw = str(post.get("intermediate") or "")
        if raw and Path(raw).is_file():
            files.append(Path(raw))
            names.append(f"{run['strategy']}-p{post.get('idx')}-去人留衣.jpg")
    if not files:
        return jsonify(error="这条记录还没有可下载的图。"), 400
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as bundle:
        for path, name in zip(files, names):
            bundle.write(path, arcname=name)
    buffer.seek(0)
    filename = f"{run['strategy']}-{run.get('product_id') or 'product'}-{run['run_id'][-6:]}.zip"
    return send_file(buffer, mimetype="application/zip", as_attachment=True,
                     download_name=filename)


@bp.post("/api/buyershow/soutui-video")
def buyershow_soutui_video():
    """搜推素材 → 发视频：用某条已生成视频在「搜推素材」里发一条单品素材。

    body: {product_id, video_key, title?, caption?, confirm?}
    """
    payload = json_payload()
    product_id = str(payload.get("product_id") or "").strip()
    video_key = str(payload.get("video_key") or "")
    if not product_id or not video_key.startswith("local:"):
        return jsonify(error="需要 product_id 和 local: 开头的 video_key。"), 400
    target = (flow.ROOT / video_key.split(":", 1)[1]).resolve()
    if not target.is_file():
        return jsonify(error="视频文件不存在。"), 400
    title = str(payload.get("title") or "")[:20]
    caption = str(payload.get("caption") or "")[:1000]
    if not title or not caption:
        # 没给文案就取该篇的标题/正文
        with db.connect() as connection:
            row = connection.execute(
                "SELECT title, body FROM buyershow_posts WHERE video_key=? LIMIT 1",
                (video_key,)).fetchone()
        if row is not None:
            title = title or str(row["title"] or "")[:20]
            caption = caption or str(row["body"] or "")[:1000]
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        blocked = engine.copy_block(connection, shop, product_id, title, caption) \
            if payload.get("confirm") else ""
        if blocked:
            return jsonify(error=blocked), 409
        rpa_id = engine.enqueue_soutui_video(connection, shop, product_id, str(target),
                                            title=title, caption=caption,
                                            confirm=bool(payload.get("confirm")))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, title=title,
                   message="已排队搜推素材发视频" + ("（会点确认）" if payload.get("confirm")
                                                 else "（只填不发）"))


@bp.post("/api/buyershow/soutui")
def buyershow_soutui():
    """搜推素材位：给某商品在「素材中心 → 搜推素材」里发布素材（默认只诊断不提交）。

    body: {product_id, video_key?, confirm?}；video_key 用 local: 前缀的已生成视频。
    """
    payload = json_payload()
    product_id = str(payload.get("product_id") or "").strip()
    if not product_id:
        return jsonify(error="需要 product_id。"), 400
    video_key = str(payload.get("video_key") or "")
    video_path = ""
    if video_key.startswith("local:"):
        target = (flow.ROOT / video_key.split(":", 1)[1]).resolve()
        if not target.is_file():
            return jsonify(error="视频文件不存在。"), 400
        video_path = str(target)
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        rpa_id = engine.enqueue_soutui_publish(connection, shop, product_id, video_path,
                                               confirm=bool(payload.get("confirm")))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id,
                   message="已排队搜推素材发布" + ("（会点确定）" if payload.get("confirm")
                                                 else "（诊断模式，不点确定）"))


@bp.post("/api/buyershow/video-publish")
def buyershow_video_publish():
    """把已生成的视频发到三个位置之一：光合 / 主图视频位 / 搜推素材位。

    target: guanghe | main | soutui
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    target = str(payload.get("target") or "guanghe").strip().lower()
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    dry_run = payload.get("dry_run")
    dry_run = True if dry_run is None else bool(dry_run)
    with db.connect() as connection:
        if target == "guanghe":
            rpa_id, error = engine.enqueue_buyershow_guanghe_video(
                connection, run_id, product_id, idx, dry_run=dry_run,
                link_product_id=str(payload.get("link_product_id") or ""))
        elif target == "main":
            rpa_id, error = engine.enqueue_buyershow_main_video(connection, run_id, product_id, idx)
        elif target == "soutui":
            return jsonify(error="搜推素材位的发布流程还没接入执行端（const.POSITION_TARGET 里 "
                                 "micro_detail.auto=False），当前会出发布包，需要人工上传。"), 400
        else:
            return jsonify(error="target 只能是 guanghe / main / soutui。"), 400
    if not rpa_id:
        return jsonify(error=error or "排队失败"), 400
    engine.wake()
    label = {"guanghe": "光合发视频", "main": "主图视频位"}.get(target, target)
    return jsonify(ok=True, rpa_id=rpa_id, target=target, dry_run=dry_run,
                   message=f"已排队：{label}" + ("（只填不发）" if dry_run and target == "guanghe" else ""))


@bp.post("/api/buyershow/video")
def buyershow_video():
    """买家秀 → 图生视频：把这一篇勾选的图变成一条短视频（后台跑，接口秒回）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    picks = payload.get("picks")
    if picks is not None and not isinstance(picks, (list, tuple)):
        return jsonify(error="picks 必须是图片下标数组（0 起）。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.make_video(
                connection, run_id, product_id, idx,
                picks=picks, prompt=payload.get("prompt") or "",
                duration=int(payload.get("duration") or 8),
                ratio=str(payload.get("ratio") or ""),
                resolution=str(payload.get("resolution") or ""),
                model=str(payload.get("model") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.post("/api/buyershow/guanghe")
def buyershow_guanghe():
    """买家秀 → 光合「发图文」：把这一篇的 4 张图 + 文案填进发布编辑器。

    dry_run=true（默认）只填不发，用来验证入口与填表；false 才真的点发布。
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    dry_run = payload.get("dry_run")
    dry_run = True if dry_run is None else bool(dry_run)
    link_product_id = str(payload.get("link_product_id") or "").strip()
    picks = payload.get("picks")
    if picks is not None and not isinstance(picks, (list, tuple)):
        return jsonify(error="picks 必须是图片下标数组（0 起）。"), 400
    with db.connect() as connection:
        rpa_id, error = engine.enqueue_buyershow_guanghe(connection, run_id, product_id, idx,
                                                        dry_run=dry_run,
                                                        link_product_id=link_product_id,
                                                        picks=picks)
    if not rpa_id:
        return jsonify(error=error or "排队失败"), 400
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, dry_run=dry_run, picks=picks,
                   link_product_id=link_product_id or product_id,
                   message=("已排队光合自检填充（只填不发）" if dry_run else "已排队光合发布（真的点发布）"))


@bp.post("/api/buyershow/soutui-merge")
def buyershow_soutui_merge():
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    if not run_id or not item_id(product_id):
        return jsonify(error="请选择同一批次、同一商品的原篇"), 400
    try:
        with db.connect() as connection:
            result = buyershow.merge_soutui_images(connection, run_id, product_id, payload.get("sources"))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.post("/api/buyershow/soutui-image")
def buyershow_soutui_image():
    """买家秀 → 搜推素材「发图文」：发布素材 ▾ → 发图文 → 上传图片 + 标题 + 描述 → 确认。

    body: {run_id, product_id, idx, picks?, link_product_id?, dry_run?}
    dry_run=true（默认）只填不发；false 才真的点「确认」。
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    dry_run = payload.get("dry_run")
    dry_run = True if dry_run is None else bool(dry_run)
    link_product_id = str(payload.get("link_product_id") or "").strip()
    picks = payload.get("picks")
    if picks is not None and not isinstance(picks, (list, tuple)):
        return jsonify(error="picks 必须是图片下标数组（0 起）。"), 400
    with db.connect() as connection:
        rpa_id, error = engine.enqueue_soutui_image(connection, run_id, product_id, idx,
                                                    dry_run=dry_run,
                                                    picks=picks,
                                                    link_product_id=link_product_id)
        if rpa_id and not dry_run:
            # 人工点的发布：自动处理的计数从头算（之前停在「需人工」的篇，人工重发后还能再自动处理）
            connection.execute("UPDATE buyershow_posts SET auto_fix='' WHERE run_id=? AND product_id=? AND idx=?",
                               (run_id, product_id, idx))
    if not rpa_id:
        return jsonify(error=error or "排队失败"), 400
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, dry_run=dry_run, picks=picks,
                   link_product_id=link_product_id or product_id,
                   message=("已排队搜推图文自检填充（只填不发）" if dry_run
                            else "已排队搜推图文发布（会点确认）"))


@bp.post("/api/buyershow/soutui-delete")
def buyershow_soutui_delete():
    """删掉一篇已发布的搜推图文（只有新发布时记过 contentId 的篇能删）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    with db.connect() as connection:
        rpa_id, error = engine.enqueue_soutui_delete(connection, run_id, product_id, idx)
    if not rpa_id:
        return jsonify(error=error or "排队失败"), 400
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message="已排队删除搜推帖（平台接口）")


@bp.get("/api/buyershow/todo")
def buyershow_todo():
    """待人工发布清单（图已在图片空间），供发布中心直接处理。"""
    with db.connect() as connection:
        data = buyershow.todo(connection, int(request.args.get("limit") or 50))
    return jsonify(ok=True, **data)


@bp.post("/api/buyershow/retry")
def buyershow_retry():
    """把「没有主图」拦下来的篇救回来。

    body: {run_id, products?: [商品ID...], idx?: 篇序号, collect?: true}
    collect=true 会先按商品派「采集商品素材」任务（扩展开商品页采主图），采完再点一次本接口即可。
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return jsonify(error="需要 run_id。"), 400
    products = payload.get("products")
    if products is not None and not isinstance(products, (list, tuple)):
        return jsonify(error="products 必须是商品ID数组。"), 400
    idx = payload.get("idx")
    if idx is not None and (type(idx) is not int or idx < 1 or not products or len(products) != 1):
        return jsonify(error="重排单篇需要一个商品 ID 和有效的篇序号。"), 400
    queued = []
    skipped_collect = []
    with db.connect() as connection:
        run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?",
                                 (run_id,)).fetchone()
        if run is None:
            return jsonify(error="批次不存在。"), 404
        shop_id = str(run["shop_id"] or "")
        if payload.get("collect"):
            targets = [str(item) for item in (products or [])]
            if not targets:
                rows = connection.execute(
                    "SELECT product_id FROM buyershow_items WHERE run_id=?"
                    " AND COALESCE(input_oss_key,'')=''", (run_id,)).fetchall()
                targets = [str(row["product_id"]) for row in rows]
            # 已经在排队/在跑的采集任务别重复派（否则每点一次重排就再开一遍商品页）
            pending = set()
            for row in connection.execute(
                    "SELECT payload FROM rpa_queue WHERE action='collect_product'"
                    " AND status IN ('queued','claimed')"):
                try:
                    pending.add(str(json.loads(row["payload"] or "{}").get("product_id") or ""))
                except ValueError:
                    continue
            for product_id in targets:
                # 本地已经有素材 → 不用再开商品页
                if buyershow.resolve_main_image(product_id, shop_id):
                    skipped_collect.append({"product_id": product_id, "reason": "已有素材"})
                    continue
                if product_id in pending:
                    skipped_collect.append({"product_id": product_id, "reason": "采集已排队"})
                    continue
                # 先放掉读锁再写，别和引擎线程抢锁（WAL 下读事务会挡住写）
                connection.commit()
                rpa_id, error = engine.enqueue_collect_materials(connection, product_id, shop_id,
                                                                run_id=run_id)
                connection.commit()
                if rpa_id:
                    queued.append({"product_id": product_id, "rpa_id": rpa_id})
                else:
                    queued.append({"product_id": product_id, "error": error})
        try:
            result = buyershow.retry_missing(connection, run_id, picks_products=products, idx=idx)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, collect=queued, collect_skipped=skipped_collect, **result)


@bp.post("/api/buyershow/stop")
def buyershow_stop():
    """终止一批买家秀：未出图的篇取消、批次转 cancelled、本批排队的采集任务撤掉。

    body: {run_id}
    已经提交给平台的篇叫不回来（点数不退），但不会再往后接。
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return jsonify(error="需要 run_id。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.stop_run(connection, run_id)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/buyershow/regenerate")
def buyershow_regenerate():
    """原篇重出。replace_indices 表示需要替换的图位，从 0 开始。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.regenerate_post(connection, run_id, product_id, idx,
                                                payload.get("replace_indices"), payload.get("image_revision"))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result, message=f"第 {idx} 篇已排队重出 {result['count']} 张")


@bp.post("/api/buyershow/resume")
def buyershow_resume():
    """暂停之后接着跑：把被终止取消的篇放回队列（只恢复已有主图的商品）。

    body: {run_id}
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return jsonify(error="需要 run_id。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.resume_run(connection, run_id)
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/rpa/cancel")
def rpa_cancel():
    """撤掉队列里还没被扩展领走的任务。

    body: {rpa_id} 撤一条；或 {action?, shop_id?, run_id?} 批量撤排队和等待审核回查的任务。
    已经 claimed（扩展正在跑）的撤不掉，只能等它自己结束或超时回队后再撤。
    """
    payload = json_payload()
    rpa_id = str(payload.get("rpa_id") or "")
    action = str(payload.get("action") or "")
    shop = str(payload.get("shop_id") or "")
    run_id = str(payload.get("run_id") or "")
    with db.connect() as connection:
        if rpa_id:
            changed = connection.execute(
                "UPDATE rpa_queue SET status='cancelled', result=?, updated_at=?"
                " WHERE rpa_id=? AND status IN ('queued','waiting_review')",
                (json.dumps({"cancelled": "人工撤销"}, ensure_ascii=False), db.now(), rpa_id)).rowcount
            return jsonify(ok=True, cancelled=changed,
                           message="已撤销" if changed else "任务不存在或已被扩展领走")
        sql = "SELECT rpa_id, payload FROM rpa_queue WHERE status IN ('queued','waiting_review')"
        args = []
        if action:
            sql += " AND action=?"
            args.append(action)
        if shop:
            sql += " AND shop_id=?"
            args.append(shop)
        targets = rows(connection.execute(sql, args))
        cancelled = 0
        for row in targets:
            if run_id:
                try:
                    if str(json.loads(row["payload"] or "{}").get("run_id") or "") != run_id:
                        continue
                except ValueError:
                    continue
            cancelled += connection.execute(
                "UPDATE rpa_queue SET status='cancelled', result=?, updated_at=?"
                " WHERE rpa_id=? AND status IN ('queued','waiting_review')",
                (json.dumps({"cancelled": "人工撤销"}, ensure_ascii=False), db.now(),
                 row["rpa_id"])).rowcount
        if cancelled:
            db.log(connection, shop or const.DEFAULT_SHOP, "local", "队列 · 人工撤销任务", "已撤销",
                   detail=f"撤销 {cancelled} 条待执行任务"
                          + (f"｜action={action}" if action else "")
                          + (f"｜批次 {run_id}" if run_id else ""))
    engine.wake()
    return jsonify(ok=True, cancelled=cancelled,
                   message=f"已撤销 {cancelled} 条排队任务（扩展正在跑的撤不掉）")


@bp.post("/api/buyershow/reverify")
def buyershow_reverify():
    """重新核对某篇的图片空间上传（只读，不扣点）。"""
    payload = json_payload()
    keyword = str(payload.get("keyword") or "").strip()
    if not keyword:
        return jsonify(error="需要 keyword（图片空间搜索关键词）。"), 400
    shop = payload.get("shop") or const.DEFAULT_SHOP
    with db.connect() as connection:
        rpa_id = engine.enqueue_buyershow_space_verify(connection, shop, keyword,
                                                       int(payload.get("expect") or 4))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message=f"已排队只读回查：{keyword}")


@bp.post("/api/buyershow/mark")
def buyershow_mark():
    """审核人确认已在平台发布成功 → 记回执（review 模式的收尾动作）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    product_id = str(payload.get("product_id") or "")
    try:
        idx = int(payload.get("idx") or 0)
    except (TypeError, ValueError):
        idx = 0
    if not run_id or not product_id or idx <= 0:
        return jsonify(error="需要 run_id / product_id / idx。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.mark_published(connection, run_id, product_id, idx,
                                              str(payload.get("note") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(**result)


@bp.get("/api/buyershow/find")
def buyershow_find():
    """跨批次找篇：?kind=soutui_failed|quality|manual|auto|slot_full|gen_failed|unsent|copy&q=商品ID&days=7"""
    try:
        days = int(request.args.get("days") or 0)
        limit = int(request.args.get("limit") or 300)
    except (TypeError, ValueError):
        days, limit = 0, 300
    with db.connect() as connection:
        data = buyershow.find_posts(connection, str(request.args.get("kind") or "soutui_failed"),
                                    str(request.args.get("q") or ""), days, limit)
    return jsonify(ok=True, **data)


@bp.post("/api/buyershow/find/archive")
def buyershow_find_archive():
    """跨批次找篇 →「标记为不再处理（归档）」/「恢复处理」。

    body: {rows: [{run_id, product_id, idx}], archive: true(默认) | false}
    归档后这些篇不再计入看板「需要人工处理」，也不出现在找篇的其它分类里。
    """
    payload = json_payload()
    selected = payload.get("rows")
    if not isinstance(selected, list) or not selected:
        return jsonify(error="rows 至少要有一项：{run_id, product_id, idx}。"), 400
    archive = payload.get("archive")
    archive = True if archive is None else bool(archive)
    with db.connect() as connection:
        result = buyershow.archive_posts(connection, selected, archive=archive)
    return jsonify(ok=True, archive=archive, **result,
                   message=(f"已标记为不再处理 {result['updated']} 篇" if archive
                            else f"已恢复处理 {result['updated']} 篇"))


@bp.post("/api/buyershow/rewrite-copy")
def buyershow_rewrite_copy():
    """按商品标题重写文案（面料只用商品标题里的词）。

    body: {run_id, product_id?, idx?, all?}；默认只改面料检查不过的篇，all=true 连没问题的也重写。
    已发布的篇不动。
    """
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return jsonify(error="需要 run_id。"), 400
    product_id = str(payload.get("product_id") or "")
    idx = payload.get("idx")
    try:
        idx = int(idx) if idx not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify(error="idx 不是数字。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.rewrite_copy(connection, run_id, product_id, idx,
                                            only_issues=not bool(payload.get("all")))
        except ValueError as error:
            return jsonify(error=str(error)), 400
    message = f"已重写 {result['rewritten']} 篇"
    if result["skipped"]:
        message += f"，跳过 {len(result['skipped'])} 篇：" + "；".join(
            f"{item['product_id']} 第 {item['idx']} 篇 {item['reason']}" for item in result["skipped"][:3])
    return jsonify(ok=True, message=message, **result)


@bp.post("/api/buyershow/review")
def buyershow_review():
    """审核：publish（按勾选发布）/ discard（这批不发）。"""
    payload = json_payload()
    run_id = str(payload.get("run_id") or "")
    action = str(payload.get("action") or "publish")
    if not run_id:
        return jsonify(error="缺少 run_id。"), 400
    with db.connect() as connection:
        try:
            result = buyershow.review(connection, run_id, action,
                                      selected=payload.get("selected") or [],
                                      picks=payload.get("picks") or {})
        except ValueError as error:
            return jsonify(error=str(error)), 400
    engine.wake()
    return jsonify(ok=True, **result)


@bp.post("/api/buyershow/token")
def buyershow_token_refresh():
    """让执行端读一次平台 ps_token（中台持有后所有生图调用都由中台直连后端）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        rpa_id = engine.enqueue_buyershow_token(connection, shop, str(payload.get("origin") or ""))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id, message="已排队：从浏览器读取素材大师 token")


@bp.post("/api/content/materials-cleanup")
def content_materials_cleanup():
    """素材库清理：删掉文件名带某前缀的多余副本（keep 里的保留）。dry_run 时只预检。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    prefix = str(payload.get("prefix") or "").strip()
    if not prefix:
        return jsonify(error="prefix 不能为空（要按文件名前缀筛副本）。"), 400
    keep = payload.get("keep") or []
    if not isinstance(keep, list):
        return jsonify(error="keep 必须是文件名数组。"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        rpa_id = engine.enqueue_materials_cleanup(
            connection, shop, prefix, keep=keep, dry_run=bool(payload.get("dry_run")),
            max_delete=int(payload.get("max_delete") or 10))
    engine.wake()
    return jsonify(ok=True, rpa_id=rpa_id,
                   message=f"已排队素材库清理：前缀「{prefix}」"
                           + (f"，保留 {', '.join(str(name) for name in keep)}" if keep else "")
                           + ("（只预检，不删除）" if payload.get("dry_run") else ""))


@bp.post("/api/content/batch")
def content_batch():
    """内容中心批量：一次把多条任务排进光合发布队列（执行端按顺序逐条执行）。"""
    payload = json_payload()
    task_ids = payload.get("task_ids") or []
    if not isinstance(task_ids, list) or not task_ids:
        return jsonify(error="至少要选一条内容任务。"), 400
    do_submit = not bool(payload.get("dry_run"))
    form = str(payload.get("form") or "image")
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        queued, skipped = engine.enqueue_content_batch(connection, task_ids, do_submit, form)
    engine.wake()
    message = (f"已排队 {len(queued)} 条" + ("" if do_submit else "（自检，不提交）"))
    if skipped:
        message += f"，跳过 {len(skipped)} 条：" + "；".join(
            f"{item['task_id'][:8]}…{item['reason']}" for item in skipped[:3])
    return jsonify(ok=True, queued=queued, skipped=skipped, message=message)


@bp.post("/api/content/shot")
def content_shot():
    """接收执行端回传的页面截图（base64 PNG），落到 data/_shots 供排查。"""
    payload = json_payload(allow_any_origin=True)
    data = str(payload.get("png") or "")
    if not data:
        return jsonify(error="缺少截图数据。"), 400
    try:
        raw = base64.b64decode(data.split(",")[-1])
    except (ValueError, AttributeError):
        return jsonify(error="截图数据不是合法 base64。"), 400
    label = re.sub(r"[^a-z0-9_-]", "", str(payload.get("label") or "shot").lower())[:40] or "shot"
    shots = Path(__file__).resolve().parent.parent / "data" / "_shots"
    shots.mkdir(parents=True, exist_ok=True)
    path = shots / f"{label}-{db.now().replace(':', '').replace('+', '_')}.png"
    path.write_bytes(raw)
    return jsonify(ok=True, path=str(path), size=len(raw))


@bp.post("/api/content/probe")
def content_probe():
    """光合发布页取证（只读）：导出页面控件结构，用来实现标题/正文/话题/商品填充。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id = engine.enqueue_content_probe(connection, shop, str(payload.get("url") or ""),
                                                payload.get("enter_editor") is not False,
                                                debug_entry=bool(payload.get("debug_entry")),
                                                image_path=str(payload.get("image_path") or ""),
                                                form=str(payload.get("form") or "image"),
                                                probe_click=str(payload.get("probe_click") or ""))
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id,
                   message="已排队入口调试（点击「发布作品」并抓取点击前后的页面变化）"
                   if payload.get("debug_entry")
                   else "已排队发布页取证（进入「发布作品」编辑器后只读导出控件，不提交）")


@bp.post("/api/tasks/<task_id>/copy")
def regenerate_copy(task_id):
    """按商品标题重新生成 标题 / 正文 / 话题，并把商品挂上（内容中心用）。"""
    payload = json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        task = dict(row)
        try:
            config = json.loads(task["variant_config"] or "{}")
        except (TypeError, ValueError):
            config = {}
        form = str(payload.get("form") or config.get("form") or "image")
        if form not in ("image", "video"):
            form = "image"
        config["form"] = form
        # 商品标题优先用任务里记录的，其次用商品档案（products.csv 的 catalog）
        product_title = task["title"] or ""
        if not product_title:
            try:
                product_title = str((flow.catalog().get(task["product_id"]) or {}).get("title") or "")
            except Exception:  # 商品档案读不到就用商品 ID 兜底
                product_title = ""
        product_title = product_title or task["product_id"]
        linked = json.loads(task["product_ids"] or "[]") or [task["product_id"]]
        generated = copywriting.compose(
            product_title, form=form, position=task["position_type"], linked=linked,
            extra_selling=payload.get("extra_selling") or None,
            extra_topics=payload.get("extra_topics") or None)
        if payload.get("title"):
            generated["title"] = str(payload["title"])[:40]
        if payload.get("caption"):
            generated["caption"] = str(payload["caption"])[:1000]
        problems = copywriting.validate(generated["caption"], generated["tags"],
                                        generated["product_ids"], form=form)
        connection.execute(
            """UPDATE tasks SET title=?, caption=?, tags=?, product_ids=?, variant_config=?, updated_at=?
            WHERE id=?""",
            (generated["title"], generated["caption"],
             json.dumps(generated["tags"], ensure_ascii=False),
             json.dumps(generated["product_ids"], ensure_ascii=False),
             json.dumps(config, ensure_ascii=False), db.now(), task_id))
    return jsonify(ok=True, form=form, **generated, problems=problems,
                   message="已生成文案" + ("（有需要确认的问题）" if problems else ""))


@bp.post("/api/tasks/<task_id>/review")
def review_task(task_id):
    payload = json_payload()
    result = payload.get("result")
    if result not in ("pass", "reject"):
        return jsonify(error="请选择通过或退回。"), 400
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        task = dict(row)
        if task["status"] != "review":
            return jsonify(error="该任务不在待检查状态。"), 409
        if result == "pass":
            engine.transition(connection, task, "ready", note=str(payload.get("note") or "人工抽检通过"), channel="local")
        else:
            connection.execute("UPDATE tasks SET retry_count=retry_count+1 WHERE id=?", (task_id,))
            engine.transition(connection, task, "generating", note="人工退回重做", reason="review_rejected", channel="local")
            connection.execute("UPDATE tasks SET status='pending', updated_at=? WHERE id=?", (db.now(), task_id))
    engine.wake()
    return jsonify(ok=True)


@bp.post("/api/tasks/<task_id>/retry")
def retry_task(task_id):
    json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        task = dict(row)
        if task["status"] not in ("failed", "needs_attention", "circuit_open", "unknown", "review"):
            return jsonify(error="当前状态不支持重新排队。"), 409
        # 已有成片且失败在发布侧时，回到待发布而不是重新生成，避免浪费已产出的素材。
        publish_side = ("no_service", "quota_blocked", "switch_exhausted", "readback_failed", "shop_suspended")
        has_asset = bool(task["asset"]) and (db.DATA / "output" / task["id"] / task["asset"] / "video.mp4").is_file()
        target = "ready" if has_asset and task["terminal_reason"] in publish_side else "pending"
        connection.execute(
            "UPDATE tasks SET status=?, retry_count=0, terminal_reason='', publish_requested=0, notes=?, updated_at=? WHERE id=?",
            (target, "已回到待发布，可重新提交" if target == "ready" else "已重新排队", db.now(), task_id))
        connection.execute("INSERT INTO task_events VALUES (?, ?, ?, ?, 'local', 'retry', '', ?)",
                           (uuid4().hex, task_id, task["status"], target, db.now()))
        db.log(connection, task["shop_id"], "local", "重新排队", "排队", task_id=task_id, detail=f"→ {target}")
    engine.wake()
    return jsonify(ok=True, status=target, status_label=const.STATUS_LABEL[target])


@bp.post("/api/tasks/<task_id>/cancel")
def cancel_task(task_id):
    json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        task = dict(row)
        if not engine.transition(connection, task, "cancelled", note="人工取消", reason="cancelled"):
            return jsonify(error="该状态不允许取消。"), 409
    return jsonify(ok=True)


@bp.post("/api/tasks/<task_id>/publish")
def publish_task(task_id):
    payload = json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            return jsonify(error="任务不存在。"), 404
        ok, message = engine.request_publish(connection, dict(row), exec_channel=payload.get("channel", ""),
                                             caption=payload.get("caption"))
    engine.wake()
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.get("/api/tasks/<task_id>/<any(cover.jpg,video.mp4,package.zip):name>")
def task_output(task_id, name):
    with db.connect() as connection:
        row = connection.execute("SELECT product_id, asset, position_type FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        abort(404)
    work = db.DATA / "output" / task_id / (row["asset"] or "")
    if not (work / name).is_file():
        abort(404)
    download_name = f"{row['product_id']}-{row['position_type']}-{name}"
    return send_from_directory(work, name, as_attachment=name == "package.zip", download_name=download_name)


# ------------------------------------------------------------------ 素材
@bp.route("/api/materials/raw", methods=["GET", "OPTIONS"])
def materials_raw():
    """把本地成片原样吐给扩展：跨域 iframe 里的上传控件要 File 对象，只能这样取字节。

    - 只允许读项目目录下的文件，避免变成任意文件下载口；
    - 会带上 Private Network Access 与 CORS 头：千牛页面是公网 HTTPS，来拉 127.0.0.1
      属于「公网访问本地网络」，Chrome 要求预检响应里显式允许，否则就是 Failed to fetch。
    """
    if request.method == "OPTIONS":
        response = jsonify(ok=True)
    else:
        raw_path = str(request.args.get("path") or "").strip()
        if not raw_path:
            return jsonify(error="缺少 path。"), 400
        target = Path(raw_path).resolve()
        root = Path(db.DATA).resolve().parent
        if root not in target.parents and target != root:
            return jsonify(error="只允许读取项目目录内的文件。"), 403
        if not target.is_file():
            return jsonify(error=f"文件不存在：{target}"), 404
        suffix = target.suffix.lower()
        types = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
                 ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
        response = send_file(target, mimetype=types.get(suffix, "application/octet-stream"))
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    response.headers["Access-Control-Allow-Headers"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    return response


@bp.post("/api/materials/local/scan")
def materials_local_scan():
    """扫描本地文件夹里的图片/视频（只读）。body: {path, recursive?, limit?, kind?}"""
    payload = json_payload()
    from . import localfiles

    try:
        result = localfiles.scan(payload.get("path") or "",
                                 recursive=bool(payload.get("recursive")),
                                 limit=int(payload.get("limit") or localfiles.MAX_FILES),
                                 kind=str(payload.get("kind") or ""))
    except (TypeError, ValueError) as error:
        return jsonify(error=str(error)), 400
    return jsonify(ok=True, **result)


@bp.get("/api/materials/local/thumb")
def materials_local_thumb():
    """本地素材缩略图（图片缩放 / 视频抽首帧），带缓存。"""
    from . import localfiles

    try:
        # 2026-12-25：灯箱里要看大图 → 允许按需生成更大尺寸的缩略图（默认仍是 168 的卡片图）
        raw_size = str(request.args.get("size") or "").strip()
        size = max(64, min(1400, int(raw_size))) if raw_size.isdigit() else 168
        target = localfiles.thumbnail(request.args.get("path") or "", size)
    except localfiles.ScanError as error:
        return jsonify(error=str(error)), 400
    response = Response(target.read_bytes(), mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, max-age=600"
    return response


@bp.get("/api/materials/local/file")
def materials_local_file():
    """本地素材原图/原视频（点缩略图预览用，支持 Range）。"""
    from . import localfiles

    try:
        target = localfiles.preview(request.args.get("path") or "")
    except localfiles.ScanError as error:
        return jsonify(error=str(error)), 400
    suffix = target.suffix.lower()
    types = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
             ".mkv": "video/x-matroska", ".avi": "video/x-msvideo", ".m4v": "video/mp4",
             ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}
    mimetype = types.get(suffix, "application/octet-stream")
    if suffix in (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"):
        return _range_file_response(target, mimetype)
    response = Response(target.read_bytes(), mimetype=mimetype)
    response.headers["Cache-Control"] = "private, max-age=600"
    return response


def _range_file_response(target, mimetype, chunk_size=1024 * 256):
    """视频按 Range 返回，浏览器 <video> 才能拖进度。"""
    total = target.stat().st_size
    start, end = 0, total - 1
    header = request.headers.get("Range") or ""
    match = re.match(r"bytes=(\d*)-(\d*)", header)
    if match:
        if match.group(1):
            start = int(match.group(1))
        if match.group(2):
            end = min(int(match.group(2)), total - 1)
    length = max(0, end - start + 1)
    with target.open("rb") as handle:
        handle.seek(start)
        chunk = handle.read(length)
    response = Response(chunk, status=206 if header else 200, mimetype=mimetype)
    response.headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Content-Length"] = str(len(chunk))
    return response


@bp.get("/api/materials")
def materials_view():
    with db.connect() as connection:
        assets = rows(connection.execute(
            """SELECT a.*, t.position_type, t.title FROM assets a JOIN tasks t ON t.id=a.task_id
            WHERE a.asset_type<>'成片' ORDER BY a.created_at DESC LIMIT 200"""))
        levels = rows(connection.execute(
            """SELECT source_level, COUNT(*) AS total FROM assets WHERE asset_type<>'成片'
            GROUP BY source_level ORDER BY source_level"""))
        missing = rows(connection.execute(
            """SELECT id, product_id, style_code, module, position_type, status, notes, updated_at FROM tasks
            WHERE status IN ('failed','needs_attention') AND terminal_reason IN ('materials_missing','materials_insufficient')
            ORDER BY updated_at DESC LIMIT 60"""))
        coverage = rows(connection.execute(
            """SELECT shop_id, COUNT(*) AS products FROM style_mappings GROUP BY shop_id"""))
        browser = []
        browser_main = browser_detail = 0
        latest_capture = ""
        folder = db.DATA / "browser-materials"
        if folder.is_dir():
            for path in sorted(folder.glob("*/*/manifest.json"))[:200]:
                try:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                assets = saved.get("assets") or []
                mains = [a for a in assets if a.get("asset_type") == "商品主图"]
                details = [a for a in assets if a.get("asset_type") == "商品详情图"]
                browser_main += len(mains)
                browser_detail += len(details)
                captured = str(saved.get("captured_at") or "")
                latest_capture = max(latest_capture, captured)
                browser.append({
                    "shop_id": saved.get("shop_id", ""), "product_id": saved.get("product_id", ""),
                    "title": saved.get("title", ""), "captured_at": captured,
                    "count": len(assets), "main": len(mains), "detail": len(details),
                })
        # L1/L2 属于淘宝开放平台接口，没有授权就是 0 条；别再显示成"占比 0%"让人以为素材都没归集
        try:
            official_ready = bool(all(flow.shop_credentials(const.DEFAULT_SHOP)))
        except Exception:  # noqa: BLE001
            official_ready = False
        shophosts = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
    return jsonify(assets=assets, levels=levels, missing=missing, coverage=coverage,
                   browser=browser, shops=shophosts,
                   browser_summary={
                       "products": len(browser),
                       "main_images": browser_main,
                       "detail_images": browser_detail,
                       "latest_capture": latest_capture,
                   },
                   official_ready=official_ready,
                   source_levels=[{"code": code, "label": label} for code, label in const.SOURCE_LEVELS])


@bp.post("/api/materials/preflight")
def materials_preflight():
    payload = json_payload(allow_any_origin=True)
    values = payload.get("product_ids") or []
    if isinstance(values, str):
        values = [value for value in re.split(r"[\s,，]+", values) if value]
    if not isinstance(values, list) or not 1 <= len(values) <= 50 or any(not item_id(v) for v in values):
        return jsonify(error="每次可检查 1–50 个商品 ID。"), 400
    shop = payload.get("shop_id", const.DEFAULT_SHOP)
    result = []
    with db.connect() as connection:
        for product in dict.fromkeys(values):
            browser = flow.load_browser_materials(product, shop)
            directory = flow.material_directory(product, shop)
            local = flow.local_photos(directory / "主图", "商品主图") + flow.local_photos(directory, "商品主图")
            credentials = flow.shop_credentials(shop)
            state = channels.state(connection, shop, "official_read")
            result.append({
                "product_id": product,
                "official": bool(all(credentials) and state["state"] != "OPEN"),
                "browser": bool(browser),
                "local": len(local),
                "ready": bool(browser or local or (all(credentials) and state["state"] != "OPEN")),
                "catalog": bool(flow.catalog().get(product)),
            })
    return jsonify(items=result)


@bp.post("/api/materials/browser")
def push_browser_materials():
    """浏览器扩展把当前商品页的主图/详情图推到中台（L3 通道）。"""
    payload = json_payload(allow_any_origin=True)
    payload.setdefault("shop_id", const.DEFAULT_SHOP)
    if not shop_key(payload["shop_id"]):
        return jsonify(error="店铺标识无效。"), 400
    try:
        counts = flow.save_browser_materials(payload)
    except (flow.WorkflowError, ValueError) as error:
        return jsonify(error=str(error)), 400
    except OSError:
        return jsonify(error="素材保存失败，请检查本机数据目录。"), 500
    with db.connect() as connection:
        db.log(connection, payload["shop_id"], "rpa", "采集商品素材", "成功",
               detail=f"{payload.get('product_id')} 主图 {counts['main_count']} 张 / 详情图 {counts['detail_count']} 张"
                      + ("｜标题是占位词，已排队用商品详情接口补回" if counts.get("title_missing") else ""))
        if counts.get("title_missing"):
            # 后台抓 HTML 常拿到「商品详情」这种占位标题：立刻派一条商品详情接口补标题，
            # 不让空标题流到画像/文案/提示词里（2026-12-19）
            engine.enqueue_page_mtop(connection, payload["shop_id"], "mtop.taobao.pcdetail.data.get",
                                     {"id": str(payload["product_id"]), "detail_v": "3.3.2", "exParams": "{}"},
                                     fix_title=str(payload["product_id"]))
            engine.wake()
    return jsonify(ok=True, **counts)


# ------------------------------------------------------------------ 成片与查重
@bp.get("/api/outputs")
def outputs_view():
    with db.connect() as connection:
        records = []
        for row in connection.execute(
            """SELECT t.id, t.product_id, t.style_code, t.module, t.position_type, t.status, t.generator,
            t.caption, t.asset, t.updated_at, t.ai_label, t.retry_count, t.duration_target, t.title
            FROM tasks t WHERE t.asset<>'' ORDER BY t.updated_at DESC LIMIT 120"""):
            record = dict(row)
            work = db.DATA / "output" / row["id"] / (row["asset"] or "")
            record["files"] = [(work / name).is_file() for name in ("video.mp4", "cover.jpg", "package.zip")]
            check = connection.execute(
                "SELECT similarity_score, check_result, created_at, detail FROM checks WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
                (row["id"],)).fetchone()
            record["similarity"] = check["similarity_score"] if check else None
            record["check_result"] = check["check_result"] if check else ""
            try:
                record["compared"] = int((json.loads(check["detail"] or "{}") or {}).get("compared") or 0) if check else 0
            except (TypeError, ValueError):
                record["compared"] = 0
            record["status_label"] = const.STATUS_LABEL.get(record["status"], record["status"])
            record["position_label"] = const.POSITION_LABEL.get(record["position_type"], record["position_type"])
            record["generator_label"] = const.MODEL_LABEL.get(record["generator"], record["generator"])
            records.append(record)
        checks = rows(connection.execute(
            """SELECT c.*, t.product_id, t.position_type FROM checks c JOIN tasks t ON t.id=c.task_id
            ORDER BY c.created_at DESC LIMIT 100"""))
        for check in checks:
            try:
                check["detail"] = json.loads(check.get("detail") or "{}")
            except (TypeError, ValueError):
                check["detail"] = {}
        summary = {row["check_result"]: row["total"] for row in connection.execute(
            "SELECT check_result, COUNT(*) AS total FROM checks GROUP BY check_result")}
        settings = db.all_settings(connection)
    return jsonify(outputs=records, checks=checks, summary=summary,
                   thresholds={"warn": settings.get("dedupe_warn"), "block": settings.get("dedupe_block"),
                               "frames": settings.get("dedupe_frames")})


# ------------------------------------------------------------------ 发布中心
@bp.get("/api/publishes")
def publishes_view():
    since = day_starts()
    with db.connect() as connection:
        records = rows(connection.execute(
            """SELECT p.*, t.product_id, t.style_code, t.title, t.status AS task_status
            FROM publishes p JOIN tasks t ON t.id=p.task_id ORDER BY p.created_at DESC LIMIT 200"""))
        for record in records:
            record["exec_label"] = const.CHANNEL_LABEL.get(record["exec_channel"], record["exec_channel"])
            record["position_label"] = const.POSITION_LABEL.get(record["position_type"], record["position_type"])
            record["task_status_label"] = const.STATUS_LABEL.get(record["task_status"], record["task_status"])
        ready = [task_brief(connection, row) for row in connection.execute(
            "SELECT * FROM tasks WHERE status='ready' ORDER BY priority DESC, created_at LIMIT 100")]
        queue = rows(connection.execute(
            "SELECT * FROM rpa_queue WHERE status IN ('queued','claimed') ORDER BY created_at LIMIT 40"))
        for item in queue:
            item["payload"] = json.loads(item["payload"] or "{}")
        quotas = []
        for row in connection.execute(
            """SELECT t.product_id, p.position_type, COUNT(*) AS total FROM publishes p
            JOIN tasks t ON t.id=p.task_id
            WHERE p.created_at>=? AND p.status IN ('submitted','published','publishing')
            GROUP BY t.product_id, p.position_type""", (since,)):
            quotas.append(dict(row))
        settings = db.all_settings(connection)
        density = channels.publish_density(connection, const.DEFAULT_SHOP)
    return jsonify(publishes=records, ready=ready, queue=queue, quotas=quotas,
                   rpa_online=engine.rpa_online(), density=density,
                   limits={"safe": settings.get("product_daily_safe"), "cap": settings.get("product_daily_cap")},
                   channels=[{"code": code, "label": label} for code, label in const.CHANNELS])


# ------------------------------------------------------------------ 通道与风控
def _channels_view(connection):
    shops = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
    result = []
    for shop in shops:
        states = {}
        for row in channels.states(connection, shop["shop_id"]):
            states[row["channel"]] = {
                "state": row["state"], "label": const.STATE_LABEL.get(row["state"], row["state"]),
                "reason": row["reason"], "cooldown_until": row["cooldown_until"],
                "half_open_test_task": row["half_open_test_task"], "updated_at": row["updated_at"],
                "channel_label": const.CHANNEL_LABEL.get(row["channel"], row["channel"]),
            }
        guard = channels.guard(connection, shop["shop_id"])
        result.append({
            "shop_id": shop["shop_id"], "label": shop["label"], "channels": states,
            "suspended": bool(guard["suspended"]), "suspend_reason": guard["reason"],
            "switches_hour": channels.switch_count_last_hour(connection, shop["shop_id"]),
        })
    return {"shops": result, "rpa_online": engine.rpa_online()}


@bp.get("/api/channels")
def channels_view():
    since = day_starts(1)
    with db.connect() as connection:
        view = _channels_view(connection)
        switches = rows(connection.execute(
            """SELECT s.*, t.product_id FROM switch_log s LEFT JOIN tasks t ON t.id=s.task_id
            WHERE s.created_at>=? ORDER BY s.created_at DESC LIMIT 60""", (since,)))
        logs = rows(connection.execute(
            """SELECT * FROM execution_logs WHERE created_at>=? AND error_type<>'' ORDER BY created_at DESC LIMIT 80""",
            (since,)))
        budgets = db.all_settings(connection)
        alerts = rows(connection.execute(
            "SELECT * FROM alerts ORDER BY created_at DESC LIMIT 40"))
        queue = submissions.queue_view(connection, const.DEFAULT_SHOP, limit=40)
    return jsonify(ok=True,
                   channels=view,
                   switches=switches, errors=logs, alerts=alerts,
                   queue=queue,
                   rpa=engine.rpa_info(),
                   budgets={"switch_per_hour": budgets.get("shop_switch_budget"),
                            "cooldown": const.DEFAULT_COOLDOWN},
                   error_types=[{"code": code, "label": label} for code, label in const.ERROR_TYPES],
                   states=[{"code": code, "label": label} for code, label in const.STATE_LABEL.items()])


@bp.post("/api/channels/<shop>/<channel>")
def channel_action(shop, channel):
    payload = json_payload()
    action = payload.get("action")
    if not shop_key(shop) or channel not in const.CHANNEL_CODES:
        return jsonify(error="店铺或通道无效。"), 400
    with db.connect() as connection:
        if action == "open":
            channels.open_channel(connection, shop, channel, str(payload.get("reason") or "人工熔断")[:200])
        elif action == "close":
            channels.close_channel(connection, shop, channel, str(payload.get("reason") or "人工恢复")[:200])
        elif action == "probe":
            channels.start_probe(connection, shop, channel, "")
            db.log(connection, shop, channel, "接入试探", "试探")
        elif action == "resume":
            channels.resume(connection, shop, str(payload.get("reason") or "人工恢复"))
        else:
            return jsonify(error="不支持的操作。"), 400
        view = _channels_view(connection)
    return jsonify(ok=True, **view)


# ------------------------------------------------------------------ 批量提报（商机发现 / 新品运营）
def _require_fresh_extension():
    """提报类动作要求执行端版本匹配，否则旧扩展会把新动作当成发布任务（会去开光合页面）。"""
    info = engine.rpa_info()
    if not info["online"]:
        return jsonify(error="浏览器扩展未连接：先在集团店浏览器加载 product-page-extension 并保持打开。"), 409
    if info["outdated"]:
        return jsonify(
            error=f"执行端版本过旧（当前 {info['version'] or '未知'}，需要 ≥ {info['min_version']}）："
                  f"请到 chrome://extensions 对「内容运营中台 · 集团店执行端」点刷新图标重新加载。"
                  f"旧版不认识提报动作，会误当发布任务去开光合页面。"), 409
    return None


@bp.get("/api/submissions")
def submissions_view():
    module = request.args.get("module", "opportunity")
    shop = request.args.get("shop", const.DEFAULT_SHOP)
    if module == "newproduct":
        return jsonify(error="新品运营已下线：平台自带「批量报名」（上传清单式）已够用，请在平台页面直接操作。"), 410
    if module not in const.BATCH_MODULES:
        return jsonify(error="该模块不产出素材，也不在此页处理。"), 400
    if not shop_key(shop):
        return jsonify(error="店铺无效。"), 400
    with db.connect() as connection:
        payload = submissions.view(connection, shop, module)
        payload["auto_run"] = opportunity_auto.status(connection, shop)
        # 2026-12-29：放开读趋势后候选行会到 200 条，整份台账（含 matched_items/matches/detail）
        # 会很大；提报面板轮询只需要计数、状态和展示字段，用 lite=1 去掉它不用的明细。
        if request.args.get("lite") in ("1", "true", "yes"):
            for item in payload.get("rows") or []:
                item.pop("matched_items", None)
                item.pop("matches", None)
                item.pop("detail", None)
        payload["rpa_online"] = engine.rpa_online()
        payload["rpa"] = engine.rpa_info()
        payload["shops"] = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
        payload["modules"] = [{"code": code, "label": const.MODULE_LABEL[code],
                               "note": const.MODULE_MODE[code]["note"]} for code in const.BATCH_MODULES]
        payload["limits"] = {
            "opportunity_quota": db.get_setting(connection, "opportunity_daily_quota", 200),
            "opportunity_daily_max": db.get_setting(connection, "opportunity_daily_max", 150),
            "opportunity_per_trend": db.get_setting(connection, "opportunity_per_trend", 5),
            "opportunity_match_mode": db.get_setting(connection, "opportunity_match_mode", "strict"),
            "newproduct_window": db.get_setting(connection, "newproduct_window_days", 30),
            "newproduct_daily_max": db.get_setting(connection, "newproduct_daily_max", 50),
        }
    return jsonify(**payload)


@bp.post("/api/submissions/discover")
def submissions_discover():
    """让扩展读取清单（趋势卡片 / 可报名新品），结果自动进入候选池。"""
    payload = json_payload()
    module = payload.get("module")
    shop = payload.get("shop") or const.DEFAULT_SHOP
    if module not in const.BATCH_MODULES:
        return jsonify(error="该模块不支持清单读取。"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        keywords = (payload.get("keywords") or "").strip()
        sort_by = (payload.get("sort_by") or "需求热度").strip()
        try:
            pages = int(payload.get("pages") or 2)
        except (TypeError, ValueError):
            pages = 2
        db.set_setting(connection, "opportunity_discover_keywords", keywords)
        db.set_setting(connection, "opportunity_discover_sort", sort_by)
        db.set_setting(connection, "opportunity_discover_pages", pages)
        read_products = payload.get("read_products")
        read_products = True if read_products is None else bool(read_products)
        db.set_setting(connection, "opportunity_read_products", 1 if read_products else 0)
        try:
            max_cards = int(payload.get("max_cards") or 12)
        except (TypeError, ValueError):
            max_cards = 12
        probe_id = engine.enqueue_discover(connection, shop, module, keywords, sort_by, pages,
                                           read_products, max_cards)
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, keywords=keywords, sort_by=sort_by, pages=pages,
                   read_products=read_products,
                   message=f"已让扩展按「{sort_by}」读前 {pages} 页"
                           + (f"，关键词「{keywords}」" if keywords else "")
                           + ("，并把每个商机的可提报商品一起读回来（最多 %d 个）" % max_cards
                              if read_products else "（只读卡片，不读商品）")
                           + "，完成后候选与匹配一起出现")


@bp.post("/api/submissions/api-discover")
def submissions_api_discover():
    """接口版读取清单：直接调平台接口（商机列表 + 可提报商品），不依赖页面 DOM 点击。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    try:
        max_cards = int(payload.get("max_cards") or engine.API_DISCOVER_MAX_TRENDS)
    except (TypeError, ValueError):
        max_cards = engine.API_DISCOVER_MAX_TRENDS
    try:
        pages = int(payload.get("pages") or engine.API_DISCOVER_MAX_PAGES)
    except (TypeError, ValueError):
        pages = engine.API_DISCOVER_MAX_PAGES
    with db.connect() as connection:
        probe_id = engine.enqueue_api_discover(connection, shop, max_cards,
                                               payload.get("read_products") is not False, pages)
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, max_cards=max_cards, pages=pages,
                   message=f"已排队接口读取（列表翻 {pages} 页，最多 {max_cards} 个商机）")


@bp.post("/api/submissions/api-probe")
def submissions_api_probe():
    """接口侦察：重载商机页并点搜索，记录平台接口清单、检查 mtop SDK 是否可用。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id = engine.enqueue_api_probe(connection, shop)
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, message="已排队接口侦察（重载页面 + 点搜索，约 15 秒）")


@bp.post("/api/submissions/sync-status")
def submissions_sync_status():
    """回查平台审核状态：把已提报商机的审核结果和平台额度同步回台账（替代人工点通过/驳回）。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        rows = submissions.candidates(connection, shop, "opportunity", status="all", limit=200)
        wanted = [str(row["opportunity_id"]) for row in rows
                  if row["opportunity_id"] and row["status"] in ("submitted", "approved", "rejected", "queued")]
        if not wanted:
            return jsonify(error="没有已提报的商机需要回查（先做一次提报）"), 409
        probe_id = engine.enqueue_api_status(connection, shop, wanted[:30])
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, targets=len(wanted[:30]),
                   message=f"已排队回查 {len(wanted[:30])} 个商机的平台审核状态")


@bp.post("/api/submissions/api-explore")
def submissions_api_explore():
    """通用接口探索：把 {api, data} 矩阵交给扩展在页面主世界调用，用来摸清接口参数。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    calls = payload.get("calls")
    if not isinstance(calls, list) or not calls:
        return jsonify(error="需要 calls 参数：形如 [{api, data, label}]"), 400
    clean = []
    for entry in calls[:40]:
        if not isinstance(entry, dict) or not entry.get("api"):
            continue
        clean.append({"api": str(entry["api"])[:120], "data": entry.get("data") or {},
                      "label": str(entry.get("label") or entry["api"])[:60]})
    if not clean:
        return jsonify(error="calls 里没有合法条目"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id = engine.enqueue_api_explore(connection, shop, clean, int(payload.get("timeout") or 12))
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, calls=len(clean),
                   message=f"已排队接口探索（{len(clean)} 个调用）")


@bp.post("/api/submissions/record")
def submissions_record():
    """录制模式：请运营在浏览器里手工点一次「批量提报」，扩展只记录接口，用来实现直连提报。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id = engine.enqueue_record_submit(connection, shop, int(payload.get("seconds") or 90))
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id,
                   message="已进入录制模式：现在请在集团店浏览器里手工点一次「提报」→ 勾选 → 「批量提报」，"
                           "期间不要关页面；录制结束后接口会写进 data/_shots/")


@bp.post("/api/submissions/probe")
def submissions_probe():
    """页面取证：点一次「提报」，把 DOM / iframe / 新标签页的证据写成文件，用于定位面板为何读不到。"""
    payload = json_payload()
    shop = payload.get("shop") or const.DEFAULT_SHOP
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        probe_id = engine.enqueue_probe_submit(connection, shop, str(payload.get("target_key") or "")[:120])
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id,
                   message="已让扩展做页面取证（点一次提报，抓点击前后的 DOM/iframe/新标签页），完成后证据写进 data/_shots/")


@bp.post("/api/submissions/analyze")
def submissions_analyze():
    """让扩展读出每个趋势的可提报商品，中台按「标题对得上趋势」筛选并记匹配数。"""
    payload = json_payload()
    module = payload.get("module", "opportunity")
    shop = payload.get("shop") or const.DEFAULT_SHOP
    if module != "opportunity":
        return jsonify(error="只有商机发现需要做趋势-商品匹配。"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    keys = payload.get("keys")
    with db.connect() as connection:
        rows = submissions.candidates(connection, shop, module, status="candidate", limit=60)
        rows = [row for row in rows if row.get("opportunity_id") and row.get("batch_id")]
        if keys:
            wanted = set(keys)
            rows = [row for row in rows if row["target_key"] in wanted]
        if not rows:
            return jsonify(error="还没有候选，先点「读取清单」。"), 409
        rows = rows[:40]
        targets = [{"key": row["target_key"], "opportunity_id": row["opportunity_id"]} for row in rows]
        probe_id = engine.enqueue_analyze(connection, shop, module, targets, batch_id=rows[0]["batch_id"])
        settings = db.all_settings(connection)
    engine.wake()
    return jsonify(ok=True, probe_id=probe_id, targets=len(rows),
                   mode=settings.get("opportunity_match_mode", "strict"),
                   message=f"已让扩展读取 {len(rows)} 个趋势的可提报商品，完成后会按标题匹配并回填匹配数")


@bp.post("/api/submissions/submit")
def submissions_submit():
    payload = json_payload()
    module = payload.get("module")
    shop = payload.get("shop") or const.DEFAULT_SHOP
    if module not in const.BATCH_MODULES:
        return jsonify(error="该模块不支持提报。"), 400
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    keys = payload.get("keys")
    if keys is not None and (not isinstance(keys, list) or len(keys) > 100):
        return jsonify(error="一次最多提报 100 条。"), 400
    ids = payload.get("submission_ids")
    batch_id = payload.get("batch_id")
    if module == "opportunity" and (
            not isinstance(ids, list) or not 1 <= len(ids) <= 100
            or any(not isinstance(s, str) or not s.strip() for s in ids)
            or len(set(ids)) != len(ids) or not isinstance(batch_id, str) or not batch_id.strip()
            or keys is not None or payload.get("product_ids")):
        return jsonify(error="商机提报需要本批次的选中记录，请刷新页面并重新读取清单。"), 400
    product_ids = payload.get("product_ids")
    if isinstance(product_ids, str):
        product_ids = [value for value in re.split(r"[\s,，]+", product_ids) if item_id(value)]
    if product_ids is not None and (not isinstance(product_ids, list)
                                    or any(not item_id(value) for value in product_ids)):
        return jsonify(error="商品 ID 必须是 6–20 位纯数字。"), 400
    limit = payload.get("limit", 20)
    if not isinstance(limit, int) or not 1 <= limit <= 200:
        limit = 20
    with db.connect() as connection:
        counts = payload.get("counts")
        if counts is not None and not isinstance(counts, dict):
            counts = None
        queued, skipped, message = submissions.queue_submissions(
            connection, shop, module, keys=keys, product_ids=product_ids or [], limit=limit,
            counts=counts, submission_ids=ids, batch_id=batch_id)
    engine.wake()
    if not queued:
        reason = message or "没有可提报的商机"
        if not skipped:
            reason = ("台账里还没有「读到可提报商品」的商机：先点「读取清单」等它跑完"
                      "（面板会显示已读到商品的商机数），或点「补读未匹配商品」。原话：" + reason)
        return jsonify(error=reason), 409
    return jsonify(ok=True,
                   queued=[row.get("target_key") or row.get("key") for row in queued],
                   skipped=len(skipped), message=message)


@bp.post("/api/submissions/<submission_id>/retry")
def submissions_retry(submission_id):
    """重新排队：把需人工核对/失败的记录直接排回 RPA 队列。"""
    json_payload()
    blocked = _require_fresh_extension()
    if blocked:
        return blocked
    with db.connect() as connection:
        ok, message = submissions.retry_one(connection, submission_id)
    engine.wake()
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.post("/api/submissions/<submission_id>/cancel")
def submissions_cancel(submission_id):
    """取消排队：把还没被扩展领取的项退回候选。"""
    json_payload()
    with db.connect() as connection:
        ok, message = submissions.cancel_queued(connection, submission_id)
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.post("/api/submissions/simulate")
def submissions_simulate():
    """规则试算：给一个趋势标题和若干商品标题，返回拆词结果与命中解释（不写库、不提报）。"""
    payload = json_payload()
    from . import rules

    trend = str(payload.get("trend") or "").strip()[:120]
    titles = payload.get("titles")
    if isinstance(titles, str):
        titles = [line for line in re.split(r"[\r\n]+", titles) if line.strip()]
    if not trend or not isinstance(titles, list) or not titles:
        return jsonify(error="请填写趋势标题和至少一个商品标题。"), 400
    if len(titles) > 50:
        return jsonify(error="一次最多试算 50 个商品标题。"), 400
    with db.connect() as connection:
        settings = db.all_settings(connection)
    mode = str(settings.get("opportunity_match_mode", "strict"))
    threshold = float(settings.get("opportunity_loose_threshold", 0.7) or 0.7)
    split = rules.split_trend_title(trend)
    results = [rules.explain_match(trend, str(title)[:200], mode, threshold) for title in titles]
    return jsonify(ok=True, mode=mode, threshold=threshold,
                   noun=split["noun"], aliases=list(split["aliases"]), feature=split["feature"],
                   grams=split["grams"],
                   results=results,
                   matched=sum(1 for row in results if row["matched"]))


@bp.get("/api/submissions/logs")
def submissions_logs():
    module = request.args.get("module", "opportunity")
    shop = request.args.get("shop", const.DEFAULT_SHOP)
    if module not in const.BATCH_MODULES:
        return jsonify(error="模块无效。"), 400
    with db.connect() as connection:
        return jsonify(logs=submissions.recent_logs(connection, shop, module),
                       rpa_online=engine.rpa_online())


@bp.post("/api/submissions/<submission_id>/review")
def submissions_review(submission_id):
    payload = json_payload()
    status = payload.get("status")
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM submissions WHERE submission_id=?", (submission_id,)).fetchone()
        if row is None:
            return jsonify(error="记录不存在。"), 404
        try:
            submissions.mark_reviewed(connection, submission_id, status, str(payload.get("note") or ""))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        db.log(connection, row["shop_id"], "local", f"回查提报 · {row['target_label'][:30]}", status)
    return jsonify(ok=True, status=status)


# ------------------------------------------------------------------ 内容任务看板
# 5 块看板各自只读自己的事实表，避免同一篇帖子在两张卡里重复计数：
#   成片 = 出图结果（buyershow_posts.status / publish=pending）
#   光合 = 图片空间上传 + 光合发布结果（publish / guanghe_work_id / guanghe_work_status）
#   搜推 = 搜推发布结果（soutui_status / soutui_at）
#   主图视频 = rpa_queue 的 attach_basic_video
#   商机发现 = submissions（module='opportunity'）
BOARD_TODAY = {
    "piece": "今日出图",
    "guanghe": "今日发布",
    "soutui": "今日发布",
    "main_video": "今日挂载",
    "opportunity": "今日成功提报",
}
BOARD_LABELS = {
    "piece": {"generating": "生成中", "ready": "已出图待发布", "review": "待自检",
              "submitted": "已出图·已进发布", "failed": "生成失败"},
    "guanghe": {"publishing": "待上传/发布中", "submitted": "已发布",
                "review": "审核待查", "failed": "审核不通过"},
    "soutui": {"publishing": "排队发布", "submitted": "已发布", "needs_attention": "坑位已满",
               "review": "待自检", "failed": "发布失败"},
    "main_video": {"publishing": "排队中", "submitted": "已挂载", "review": "等待千牛审核",
                   "needs_attention": "待补挂",
                   "failed": "挂载失败", "cancelled": "已取消"},
    "opportunity": {"ready": "待提报", "publishing": "提报中", "submitted": "已提报",
                    "needs_attention": "需人工核对", "failed": "提报失败"},
}
BOARD_LINK = {
    "piece": {"href": "#buyershow", "label": "看出图明细"},
    "guanghe": {"href": "#buyershow", "label": "看光合明细"},
    "soutui": {"href": "#buyershow", "label": "看搜推明细"},
    "main_video": {"href": "#publish", "label": "去发布中心"},
    "opportunity": {"href": "", "label": "打开提报面板"},
}


def board_counts(connection, code, since):
    """一块看板的（状态分布, 今日产出数）。"""
    counts = {}
    today = 0

    def add(key, total):
        total = int(total or 0)
        if total:
            counts[key] = counts.get(key, 0) + total

    if code == "piece":
        for row in connection.execute(
                "SELECT status, publish, COUNT(*) AS total FROM buyershow_posts GROUP BY 1,2"):
            status = str(row["status"] or "")
            publish = str(row["publish"] or "")
            total = row["total"]
            if status in ("new", "submitted", "generating"):
                add("generating", total)
            elif status == "failed" or publish == "upload_failed":
                add("failed", total)
            elif publish in ("guanghe_selfcheck", "video_selfcheck"):
                add("review", total)
            elif publish in ("space_ready", "uploading", "uploaded",
                             "guanghe_publishing", "video_publishing", "published"):
                # 已进光合/搜推发布链路的篇目，在成片看板里只算「已出图·已进发布」
                add("submitted", total)
            elif status == "generated":
                add("ready", total)
            else:
                add("unknown", total)
        today = connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE status='generated' AND created_at>=?",
            (since,)).fetchone()[0]
    elif code == "guanghe":
        publishing = connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE (guanghe_work_id IS NULL OR guanghe_work_id='')"
            " AND status='generated'"
            " AND publish IN ('pending','space_ready','uploading','uploaded','guanghe_publishing')").fetchone()[0]
        add("publishing", publishing)
        add("review", connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE (guanghe_work_id IS NULL OR guanghe_work_id='')"
            " AND publish IN ('guanghe_selfcheck','video_selfcheck')").fetchone()[0])
        for row in connection.execute(
                "SELECT guanghe_work_status, COUNT(*) AS total FROM buyershow_posts"
                " WHERE guanghe_work_id IS NOT NULL AND guanghe_work_id != '' GROUP BY 1"):
            text = str(row["guanghe_work_status"] or "")
            if "不通过" in text:
                add("failed", row["total"])
            elif "通过" in text:
                add("submitted", row["total"])
            else:
                add("review", row["total"])       # 待查看 / 审核中
        today = connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE publish='published'"
            " AND guanghe_work_id IS NOT NULL AND guanghe_work_id != '' AND updated_at>=?"
            " AND (soutui_at IS NULL OR soutui_at < ?)", (since, since)).fetchone()[0]
    elif code == "soutui":
        soutui_map = {"published": "submitted", "queued": "publishing", "failed": "failed",
                      "slot_full": "needs_attention", "selfcheck": "review"}
        for row in connection.execute(
                "SELECT soutui_status, COUNT(*) AS total FROM buyershow_posts"
                " WHERE soutui_status IS NOT NULL AND soutui_status != '' GROUP BY 1"):
            mapped = soutui_map.get(str(row["soutui_status"] or ""), "unknown")
            add(mapped, row["total"])
        today = connection.execute(
            "SELECT COUNT(*) FROM buyershow_posts WHERE soutui_status='published'"
            " AND soutui_at IS NOT NULL AND soutui_at>=?", (since,)).fetchone()[0]
    elif code == "main_video":
        action_map = {"done": "submitted", "failed": "failed", "cancelled": "cancelled",
                      "queued": "publishing", "claimed": "publishing", "waiting_review": "review",
                      "pending_attach": "needs_attention", "needs_human_pick": "needs_attention"}
        for row in connection.execute(
                "SELECT CASE WHEN status='done' AND json_valid(result) THEN CASE"
                " WHEN json_extract(result, '$.state') IN ('pending_attach','needs_human_pick')"
                " THEN json_extract(result, '$.state') ELSE status END ELSE status END AS outcome,"
                " COUNT(*) AS total, SUM(updated_at>=?) AS today FROM rpa_queue WHERE action='attach_basic_video'"
                " GROUP BY 1", (since,)):
            status = action_map.get(str(row["outcome"] or ""), "unknown")
            add(status, row["total"])
            if status == "submitted":
                today += row["today"]
    elif code == "opportunity":
        state_map = {"candidate": "ready", "queued": "publishing", "submitting": "publishing",
                     "submitted": "submitted", "approved": "submitted", "rejected": "submitted",
                     "needs_review": "needs_attention", "failed": "failed"}
        # 2026-12-29：只统计每个店铺「最近一次读取」的当前批。旧批的行还在库里用于追溯，
        # 但不能再混进商机发现的总数/状态分布（会出现总数 235 而当前批只有 200 的矛盾）。
        shops = [row["shop_id"] for row in connection.execute(
            "SELECT DISTINCT shop_id FROM submissions WHERE module='opportunity'")]
        for shop_id in shops:
            batch = submissions._current_batch(connection, shop_id, "opportunity")
            for row in connection.execute(
                    "SELECT status, COUNT(*) AS total FROM submissions"
                    " WHERE module='opportunity' AND shop_id=? AND batch_id=? GROUP BY 1",
                    (shop_id, batch)):
                add(state_map.get(str(row["status"] or ""), "unknown"), row["total"])
        today = submissions.today_successes(connection, None, "opportunity", since)[0]
    return counts, today


@bp.get("/api/modules")
def modules_view():
    since = day_starts()
    with db.connect() as connection:
        settings = db.all_settings(connection)
        records = []
        for code, label, host, note in const.BOARDS:
            counts, today = board_counts(connection, code, since)
            today_items = None
            if code == "opportunity":
                today_items = submissions.today_successes(connection, None, "opportunity", since)[1]
            readiness = None
            if code in const.MODULE_CODES:
                checks = rows(connection.execute(
                    "SELECT * FROM readiness_checks WHERE module=? ORDER BY check_item", (code,)))
                readiness = {
                    "passed": sum(1 for row in checks if row["result"] in ("通过", "降级")),
                    "total": len(const.READINESS_ITEMS),
                    "blocked": [row["check_item"] for row in checks if row["result"] == "未通过"],
                }
            records.append({
                "code": code, "label": label, "host": host, "metric": note,
                "counts": counts, "labels": BOARD_LABELS.get(code, {}),
                "today_label": BOARD_TODAY.get(code, "今日提交"), "published_today": today,
                "published_today_items": today_items,
                "link": BOARD_LINK.get(code, {}),
                "readiness": readiness,
                "positions": [{"code": position, "label": position_label}
                              for position, position_label in const.POSITIONS] if code == "soutui" else [],
            })
        metrics = rows(connection.execute(
            "SELECT * FROM metrics_daily ORDER BY metric_date DESC LIMIT 60"))
        variants_view = variants.matrix_view()
    return jsonify(modules=records, metrics=metrics, variants=variants_view,
                   limits={"product_daily_safe": settings.get("product_daily_safe"),
                           "product_daily_cap": settings.get("product_daily_cap"),
                           "opportunity_quota": settings.get("opportunity_daily_quota"),
                           "follow_cooldown": settings.get("follow_cooldown_days"),
                           "newproduct_window": settings.get("newproduct_window_days")})


# ------------------------------------------------------------------ 规格矩阵
@bp.get("/api/specs")
def specs_view():
    with db.connect() as connection:
        records = specs.rows(connection)
        settings = db.all_settings(connection)
    return jsonify(specs=records, render_cap=specs.RENDER_CAP,
                   base_url=None,
                   variants=variants.matrix_view(),
                   ratios=[{"code": ratio, "size": list(size)} for ratio, size in specs.RATIO_SIZES.items()],
                   generated={"height": settings.get("render_height"), "fps": settings.get("render_fps")},
                   matrix=[
                       {"position": code, "label": label, "duration": duration, "ratio": "/".join(ratios), "note": note}
                       for code, label, duration, ratios, note in (
                           ("guangguang", "逛逛短视频", "5 秒 – 15 分钟", ("1:1", "3:4", "9:16", "16:9"), "长视频主要承载位置"),
                           ("main", "主图视频", "建议 15 秒，最长 60 秒", ("3:4", "1:1", "16:9"), "主图位不使用 9:16"),
                           ("detail", "详情页短视频", "建议 15 秒，最长 60 秒", ("1:1", "3:4", "16:9"), "不含 9:16"),
                           ("micro_detail", "微详情视频", "5 秒及以上，尽量 15 秒以上", ("1:1", "3:4", "9:16", "16:9"), "与主图视频需去重"),
                           ("subscription", "订阅视频", "12 秒 – 10 分钟，推荐 1–3 分钟", ("1:1", "3:4", "9:16", "16:9"), "关注/订阅场景"),
                       )
                   ])


@bp.patch("/api/specs/<spec_id>")
def update_spec(spec_id):
    payload = json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM video_specs WHERE spec_id=?", (spec_id,)).fetchone()
        if row is None:
            return jsonify(error="规格不存在。"), 404
        fields = {}
        nullable = ("duration_min", "duration_max")
        for key, cast in (("duration_min", int), ("duration_max", int), ("duration_recommended", int),
                          ("min_resolution", int), ("default_width", int), ("default_height", int)):
            if key not in payload:
                continue
            value = payload[key]
            if value is None or value == "":
                # 时长上下限允许清空为“不限”（4.9 微详情无 15 秒上限、逛逛无上限）
                if key in nullable:
                    fields[key] = None
                    continue
                return jsonify(error=f"{key} 必须是整数。"), 400
            try:
                fields[key] = cast(value)
            except (TypeError, ValueError):
                return jsonify(error=f"{key} 必须是整数。"), 400
        if "duration_min" in fields and "duration_max" in fields and fields["duration_min"] and fields["duration_max"] \
                and fields["duration_min"] > fields["duration_max"]:
            return jsonify(error="时长下限不能大于上限。"), 400
        if "duration_recommended" in fields and fields["duration_recommended"] is not None:
            low = fields.get("duration_min", row["duration_min"])
            high = fields.get("duration_max", row["duration_max"])
            value = fields["duration_recommended"]
            if (low and value < low) or (high and value > high):
                return jsonify(error="推荐时长必须落在时长上下限之间。"), 400
        if "aspect_ratios" in payload:
            ratios = payload["aspect_ratios"]
            if not isinstance(ratios, list) or not ratios or any(value not in specs.RATIO_SIZES for value in ratios):
                return jsonify(error="画幅必须在 1:1 / 3:4 / 9:16 / 16:9 之内。"), 400
            fields["aspect_ratios"] = json.dumps(ratios)
        if "default_ratio" in payload:
            if payload["default_ratio"] not in specs.RATIO_SIZES:
                return jsonify(error="默认画幅无效。"), 400
            fields["default_ratio"] = payload["default_ratio"]
        if "extra_rules" in payload:
            fields["extra_rules"] = str(payload["extra_rules"])[:500]
        if not fields:
            return jsonify(error="没有可更新的字段。"), 400
        fields["updated_at"] = db.now()
        assignments = ", ".join(f"{key}=?" for key in fields)
        connection.execute(f"UPDATE video_specs SET {assignments} WHERE spec_id=?", (*fields.values(), spec_id))
        db.log(connection, const.DEFAULT_SHOP, "local", "更新规格矩阵", "成功", detail=spec_id)
        updated = specs.get(connection, row["position_type"])
    return jsonify(ok=True, spec=updated)


@bp.post("/api/specs/<spec_id>/reset")
def reset_spec(spec_id):
    """恢复某个位置的文档默认值（4.9 原始口径）。"""
    payload = json_payload()
    with db.connect() as connection:
        row = connection.execute("SELECT position_type FROM video_specs WHERE spec_id=?", (spec_id,)).fetchone()
        if row is None:
            return jsonify(error="规格不存在。"), 404
        spec = specs.reset_position(connection, row["position_type"])
        db.log(connection, const.DEFAULT_SHOP, "local", "恢复规格默认值", "成功",
               detail=f"{spec_id} · {payload.get('reason') or '人工恢复'}"[:200])
    return jsonify(ok=True, spec=spec)


@bp.post("/api/specs/reset-all")
def reset_specs_all():
    payload = json_payload()
    with db.connect() as connection:
        for position, *_ in const.POSITIONS:
            specs.reset_position(connection, position)
        db.log(connection, const.DEFAULT_SHOP, "local", "恢复全部规格默认值", "成功",
               detail=str(payload.get("reason") or "人工恢复")[:200])
        records = specs.rows(connection)
    return jsonify(ok=True, specs=records)


# ------------------------------------------------------------------ 准入检查
@bp.get("/api/readiness")
def readiness_view():
    module = request.args.get("module", "soutui")
    shop = request.args.get("shop", const.DEFAULT_SHOP)
    if module not in const.MODULE_CODES:
        return jsonify(error="模块无效。"), 400
    with db.connect() as connection:
        records = rows(connection.execute(
            "SELECT * FROM readiness_checks WHERE module=? AND shop_id=? ORDER BY check_item", (module, shop)))
        labels = dict(const.READINESS_ITEMS)
        for record in records:
            record["label"] = labels.get(record["check_item"], "")
        shops = rows(connection.execute("SELECT shop_id, label FROM shops ORDER BY created_at"))
        modules = [{"code": code, "label": label} for code, label, *_ in const.MODULES]
    return jsonify(checks=records, module=module, shop=shop, shops=shops, modules=modules,
                   results=list(const.READINESS_RESULTS), evidence_gate=True,
                   guide=const.READINESS_GUIDE.get(module, {}),
                   probe=const.MODULE_PROBE.get(module, {}),
                   rpa_online=engine.rpa_online())


@bp.post("/api/readiness/probe")
def readiness_probe():
    """让浏览器扩展只读打开该模块页面，把看到的事实作为准入证据回传。"""
    payload = json_payload()
    module = payload.get("module")
    shop = payload.get("shop") or const.DEFAULT_SHOP
    if module not in const.MODULE_CODES:
        return jsonify(error="模块无效。"), 400
    if not engine.rpa_online():
        return jsonify(error="浏览器扩展未连接：先在集团店浏览器加载 product-page-extension 并保持打开。"), 409
    url = str(payload.get("url") or const.MODULE_PROBE.get(module, {}).get("url") or "").strip()
    parsed = flow.guanghe_service_origin(url)
    hosts = ("taobao.com", "tmall.com", "qn.taobao.com", "creator.guanghe.taobao.com", "sale.tmall.com")
    if not parsed or not any(parsed[0] == host or parsed[0].endswith("." + host) for host in hosts):
        return jsonify(error="探测地址必须是淘宝/天猫/千牛/光合的 HTTPS 页面。"), 400
    keywords = payload.get("keywords")
    if not isinstance(keywords, list) or not 1 <= len(keywords) <= 12:
        keywords = const.MODULE_PROBE.get(module, {}).get("keywords", [])
    keywords = [str(item)[:20] for item in keywords if str(item).strip()][:12]
    with db.connect() as connection:
        rpa_id = engine.enqueue_probe(connection, shop, module, url, keywords)
    engine.wake()
    return jsonify(ok=True, probe_id=rpa_id, message="已交给浏览器扩展读取页面，完成后证据会自动写入第 1、3 项")


@bp.get("/api/readiness/probe/<rpa_id>")
def readiness_probe_status(rpa_id):
    with db.connect() as connection:
        row = connection.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
    if row is None:
        return jsonify(error="探测记录不存在。"), 404
    try:
        facts = (json.loads(row["result"] or "{}") or {}).get("facts") or {}
    except (TypeError, ValueError):
        facts = {}
    return jsonify(status=row["status"], claimed_at=row["claimed_at"], facts=facts,
                   message=(json.loads(row["result"] or "{}") or {}).get("message", "") if row["result"] else "")


@bp.post("/api/readiness")
def save_readiness():
    payload = json_payload()
    module, shop = payload.get("module"), payload.get("shop", const.DEFAULT_SHOP)
    if module not in const.MODULE_CODES:
        return jsonify(error="模块无效。"), 400
    item = int(payload.get("check_item") or 0)
    if item not in dict(const.READINESS_ITEMS):
        return jsonify(error="检查项无效。"), 400
    result = payload.get("result")
    if result not in const.READINESS_RESULTS:
        return jsonify(error="结论必须是 通过/降级/未通过/未验证。"), 400
    evidence = str(payload.get("evidence") or "")[:600]
    if result in ("通过", "降级") and not evidence:
        return jsonify(error="通过或降级必须填写证据（实测结论或降级后的行为）。"), 400
    with db.connect() as connection:
        connection.execute(
            """INSERT INTO readiness_checks
            (shop_id, module, check_item, result, evidence, fallback_behavior, blocker_reason, owner,
             planned_resolve_date, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(shop_id, module, check_item) DO UPDATE SET result=excluded.result,
            evidence=excluded.evidence, fallback_behavior=excluded.fallback_behavior,
            blocker_reason=excluded.blocker_reason, owner=excluded.owner,
            planned_resolve_date=excluded.planned_resolve_date, checked_at=excluded.checked_at""",
            (shop, module, item, result, evidence, str(payload.get("fallback_behavior") or "")[:400],
             str(payload.get("blocker_reason") or "")[:400], str(payload.get("owner") or "")[:60],
             str(payload.get("planned_resolve_date") or "")[:20], db.now()))
        db.log(connection, shop, "local", f"准入检查 · {const.MODULE_LABEL[module]}", result, detail=evidence[:200])
        records = rows(connection.execute(
            "SELECT * FROM readiness_checks WHERE module=? AND shop_id=? ORDER BY check_item", (module, shop)))
    return jsonify(ok=True, checks=records)


# ------------------------------------------------------------------ 成本与回流
@bp.get("/api/insights")
def insights_view():
    with db.connect() as connection:
        since = day_starts(13)
        daily = []
        for offset in range(13, -1, -1):
            start, end = day_starts(offset), (day_starts(offset - 1) if offset else db.now())
            produced = connection.execute(
                "SELECT COUNT(*) FROM assets WHERE asset_type='成片' AND created_at>=? AND created_at<?",
                (start, end)).fetchone()[0]
            published = connection.execute(
                "SELECT COUNT(*) FROM publishes WHERE status IN ('submitted','published') AND created_at>=? AND created_at<?",
                (start, end)).fetchone()[0]
            blocked = connection.execute(
                "SELECT COUNT(*) FROM checks WHERE check_result='block' AND created_at>=? AND created_at<?",
                (start, end)).fetchone()[0]
            checks = connection.execute(
                "SELECT COUNT(*) FROM checks WHERE created_at>=? AND created_at<?", (start, end)).fetchone()[0]
            cost = connection.execute(
                "SELECT COALESCE(SUM(cost),0) FROM generations WHERE started_at>=? AND started_at<?",
                (start, end)).fetchone()[0]
            daily.append({"date": start[:10], "produced": produced, "published": published,
                          "blocked": blocked, "checks": checks, "cost": round(float(cost), 2),
                          "unit_cost": round(float(cost) / published, 2) if published else 0})
        by_model = rows(connection.execute(
            """SELECT model_channel, COUNT(*) AS total, COALESCE(SUM(cost),0) AS cost,
            SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END) AS succeeded,
            AVG(CASE WHEN status='succeeded' THEN duration_ms END) AS average_ms
            FROM generations WHERE started_at>=? GROUP BY model_channel""", (day_starts(13),)))
        for row in by_model:
            row["label"] = const.MODEL_LABEL.get(row["model_channel"], row["model_channel"])
            row["cost"] = round(float(row["cost"]), 2)
            row["average_seconds"] = round((row["average_ms"] or 0) / 1000, 1)
            row["success_rate"] = round(row["succeeded"] / row["total"], 3) if row["total"] else 0
        by_position = rows(connection.execute(
            """SELECT t.position_type, COUNT(*) AS total, AVG(g.duration_ms) AS average_ms,
            COALESCE(SUM(g.cost),0) AS cost FROM generations g JOIN tasks t ON t.id=g.task_id
            WHERE g.started_at>=? AND g.status='succeeded' GROUP BY t.position_type""", (day_starts(13),)))
        for row in by_position:
            row["label"] = const.POSITION_LABEL.get(row["position_type"], row["position_type"])
            row["average_seconds"] = round((row["average_ms"] or 0) / 1000, 1)
            row["cost"] = round(float(row["cost"]), 2)
        metrics = rows(connection.execute(
            "SELECT * FROM metrics_daily ORDER BY metric_date DESC LIMIT 40"))
        variant_stats = rows(connection.execute(
            """SELECT t.variant_config, COUNT(DISTINCT t.id) AS tasks, COALESCE(AVG(c.similarity_score),0) AS similarity
            FROM tasks t LEFT JOIN checks c ON c.task_id=t.id WHERE t.variant_config NOT IN ('','{}')
            GROUP BY t.variant_config ORDER BY tasks DESC LIMIT 20"""))
        for row in variant_stats:
            try:
                row["config"] = json.loads(row["variant_config"])
                row["label"] = variants.describe(row["config"])
            except (TypeError, ValueError):
                row["label"] = ""
            row["similarity"] = round(float(row["similarity"]), 3)
        settings = db.all_settings(connection)
        failures = rows(connection.execute(
            """SELECT error_type, COUNT(*) AS total FROM execution_logs WHERE error_type<>'' AND created_at>=?
            GROUP BY error_type ORDER BY total DESC""", (day_starts(6),)))
    return jsonify(daily=daily, by_model=by_model, by_position=by_position, metrics=metrics,
                   variants=variant_stats, failures=failures,
                   budget={"daily": settings.get("daily_budget"), "spend_today": daily[-1]["cost"] if daily else 0})


@bp.post("/api/metrics")
def save_metrics():
    payload = json_payload()
    date = str(payload.get("metric_date") or db.today())
    shop = payload.get("shop_id") or const.DEFAULT_SHOP
    position = payload.get("position_type") or "main"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or position not in const.POSITION_CODES:
        return jsonify(error="请填写日期与内容位置。"), 400
    numbers = {}
    for key in ("published", "views", "clicks", "interactions", "featured"):
        try:
            numbers[key] = max(0, int(payload.get(key) or 0))
        except (TypeError, ValueError):
            return jsonify(error=f"{key} 必须是整数。"), 400
    try:
        conversion = max(0.0, float(payload.get("conversion") or 0))
        cost = max(0.0, float(payload.get("cost") or 0))
    except (TypeError, ValueError):
        return jsonify(error="转化与成本必须是数字。"), 400
    with db.connect() as connection:
        connection.execute(
            """INSERT INTO metrics_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(metric_date, shop_id, position_type) DO UPDATE SET published=excluded.published,
            views=excluded.views, clicks=excluded.clicks, interactions=excluded.interactions,
            featured=excluded.featured, conversion=excluded.conversion, cost=excluded.cost,
            source=excluded.source, updated_at=excluded.updated_at""",
            (date, shop, position, numbers["published"], numbers["views"], numbers["clicks"],
             numbers["interactions"], numbers["featured"], conversion, cost,
             str(payload.get("source") or "手工回流")[:60], db.now()))
    return jsonify(ok=True)


# ------------------------------------------------------------------ 设置与店铺
@bp.get("/api/settings")
def settings_view():
    with db.connect() as connection:
        values = db.all_settings(connection)
        shops = rows(connection.execute(
            """SELECT s.shop_id, s.label, s.platform_shop_id, s.note, s.created_at,
            (SELECT COUNT(*) FROM style_mappings m WHERE m.shop_id=s.shop_id) AS mappings
            FROM shops s ORDER BY s.created_at"""))
        jimeng_state = None
        try:
            from . import jimengflow

            jimeng_state = jimengflow.state(connection)
        except Exception:  # 即梦 CLI 缺失不影响设置页
            jimeng_state = {"installed": False, "ready": False, "reason": "即梦 CLI 不可用"}
        publishers = {channel: bool(flow.publisher(channel))
                      for channel in (getattr(flow, "CHANNELS", {}) or {"guanghe": 1}).keys()}
        ark = flow.ark_enabled()
        catalog = flow.catalog()
        credentials = {shop["shop_id"]: bool(all(flow.shop_credentials(shop["shop_id"]))) for shop in shops}
    return jsonify(settings=auth.mask_settings(values), shops=shops, jimeng=jimeng_state,
                   publishers=publishers,
                   seedance={"enabled": ark, "configurable": flow.win32crypt is not None},
                   catalog={"count": len(catalog), "sample": next(iter(catalog), "")},
                   credentials=credentials,
                   channels=[{"code": code, "label": label} for code, label in const.CHANNELS],
                   source_levels=[{"code": code, "label": label} for code, label in const.SOURCE_LEVELS])


@bp.post("/api/settings")
def save_settings():
    payload = json_payload()
    allowed = set(const.DEFAULTS)
    with db.connect() as connection:
        saved = {}
        for key, value in payload.items():
            if key not in allowed:
                continue
            default = const.DEFAULTS[key]
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    return jsonify(error=f"{key} 必须是整数。"), 400
                if key == "opportunity_auto" and value not in (0, 1):
                    return jsonify(error="商机自动提报开关只能是 0 或 1。"), 400
                if key == "opportunity_auto_hour" and not 0 <= value <= 23:
                    return jsonify(error="商机自动提报时间必须是 0–23 的整点。"), 400
            elif isinstance(default, float):
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    return jsonify(error=f"{key} 必须是数字。"), 400
            elif isinstance(default, str):
                value = str(value)[:200]
            db.set_setting(connection, key, value)
            saved[key] = value
        db.log(connection, const.DEFAULT_SHOP, "local", "更新设置", "成功", detail=json.dumps(saved, ensure_ascii=False)[:400])
        values = db.all_settings(connection)
    return jsonify(ok=True, settings=auth.mask_settings(values))


@bp.get("/api/guanghe/topic")
def guanghe_topic_get():
    """当前光合发布挂的话题活动名（存在 settings.guanghe_topic，空 = 跳过选话题）。"""
    with db.connect() as connection:
        topic = engine.guanghe_topic(connection)
    return jsonify(ok=True, topic=topic, has_topic=bool(topic),
                   hint="光合发布时会走：点击添加话题 → 搜索该话题 → 点结果行 → 确认提交；"
                        "找不到只记失败，不会阻断发布")


@bp.post("/api/guanghe/topic")
def guanghe_topic_set():
    """设置光合话题活动。body: {topic}；空字符串 = 跳过这一步。

    平台的话题名是官方发起的，只能填平台里真实存在的话题（要去平台「话题选择」里看）。
    """
    payload = json_payload()
    topic = str(payload.get("topic") or "").strip()
    if len(topic) > 40:
        return jsonify(error="话题名最多 40 个字。"), 400
    if any(ord(char) < 32 for char in topic):
        return jsonify(error="话题名不能包含控制字符。"), 400
    with db.connect() as connection:
        db.set_setting(connection, "guanghe_topic", topic)
        db.log(connection, const.DEFAULT_SHOP, "local", "设置光合话题", "成功",
               detail=(topic or "（已清空，发布时跳过选话题）"))
    return jsonify(ok=True, topic=topic, has_topic=bool(topic),
                   message=(f"话题已设为「{topic}」" if topic else "话题已清空：发布时跳过选话题"))


@bp.get("/api/shops")
def shops_view():
    with db.connect() as connection:
        shops = rows(connection.execute(
            """SELECT s.*, (SELECT COUNT(*) FROM style_mappings m WHERE m.shop_id=s.shop_id) AS mappings
            FROM shops s ORDER BY s.created_at"""))
        mappings = rows(connection.execute(
            "SELECT product_id, style_code FROM style_mappings ORDER BY shop_id, product_id LIMIT 500"))
    return jsonify(shops=shops, mappings=mappings)


@bp.post("/api/shops")
def add_shop():
    payload = json_payload()
    shop_id, label = payload.get("shop_id"), str(payload.get("label") or "").strip()
    if not shop_key(shop_id) or not 1 <= len(label) <= 60:
        return jsonify(error="店铺标识需小写字母开头，名称 1–60 字。"), 400
    platform = str(payload.get("platform_shop_id") or "")[:32]
    with db.connect() as connection:
        try:
            connection.execute("INSERT INTO shops VALUES (?, ?, ?, ?, ?)",
                               (shop_id, label, platform, str(payload.get("note") or "")[:200], db.now()))
        except Exception:
            return jsonify(error="店铺标识已存在。"), 409
        channels.ensure(connection, shop_id)
        for module in const.MODULE_CODES:
            for index, _label in const.READINESS_ITEMS:
                connection.execute(
                    """INSERT OR IGNORE INTO readiness_checks
                    (shop_id, module, check_item, result, evidence, fallback_behavior, blocker_reason,
                     owner, planned_resolve_date, checked_at)
                    VALUES (?, ?, ?, '未验证', '', '', '', '', '', ?)""",
                    (shop_id, module, index, db.now()))
        db.log(connection, shop_id, "local", "登记店铺", "成功")
    return jsonify(ok=True, shop_id=shop_id), 201


@bp.post("/api/shops/<shop>/mappings")
def import_mappings(shop):
    payload = json_payload()
    if not shop_key(shop):
        return jsonify(error="店铺标识无效。"), 400
    text = payload.get("csv")
    if not isinstance(text, str):
        return jsonify(error="请粘贴 item_id,style_code 两列 CSV。"), 400
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    if reader.fieldnames not in (["item_id", "style_code"], ["商品ID", "款号编码"], ["product_id", "style_code"]):
        return jsonify(error="CSV 表头应为 item_id,style_code。"), 400
    mappings = {}
    try:
        for row in reader:
            values = [(row.get(column) or "").strip() for column in reader.fieldnames]
            item, style = values
            if None in row or not item_id(item) or not re.fullmatch(r"[\w.\-]{1,64}", style):
                return jsonify(error=f"第 {reader.line_num} 行商品 ID 或款号无效。"), 400
            if item in mappings and mappings[item] != style:
                return jsonify(error=f"第 {reader.line_num} 行款号与前文冲突。"), 400
            mappings[item] = style
    except csv.Error:
        return jsonify(error="CSV 格式有误。"), 400
    if not 1 <= len(mappings) <= 500:
        return jsonify(error="一次可导入 1–500 个款号映射。"), 400
    with db.connect() as connection:
        if connection.execute("SELECT 1 FROM shops WHERE shop_id=?", (shop,)).fetchone() is None:
            return jsonify(error="店铺不存在。"), 404
        connection.executemany(
            """INSERT INTO style_mappings VALUES (?, ?, ?, ?)
            ON CONFLICT(shop_id, product_id) DO UPDATE SET style_code=excluded.style_code,
            updated_at=excluded.updated_at""",
            [(shop, item, style, db.now()) for item, style in mappings.items()])
        db.log(connection, shop, "local", "导入款号映射", "成功", detail=f"{len(mappings)} 条")
    return jsonify(ok=True, imported=len(mappings))


@bp.post("/api/p0/probe")
def probe_read():
    """官方商品读取只读探测（准入检查第 1、2 项的证据）。"""
    payload = json_payload()
    shop, product = payload.get("shop"), payload.get("product_id")
    if not shop_key(shop) or not item_id(product):
        return jsonify(error="请选择店铺并填写商品 ID。"), 400
    credentials = flow.shop_credentials(shop)
    if not all(credentials):
        return jsonify(error="该店铺未配置淘宝开放平台读取授权（TAOBAO_APP_KEY / SECRET / SESSION）。"), 409
    try:
        result = flow.lookup_taobao(product, basic=True, credentials=credentials)
    except flow.WorkflowError as error:
        with db.connect() as connection:
            channels.open_channel(connection, shop, "official_read", "授权读取探测失败，等待复核")
            connection.execute(
                "UPDATE readiness_checks SET result='未通过', evidence=?, checked_at=? WHERE shop_id=? AND check_item IN (1,2)",
                (str(error)[:400], db.now(), shop))
        return jsonify(error=str(error)), 502
    primary = len([value for value in result.get("images", []) if value])
    detail = len([value for value in result.get("detail_images", []) if value])
    with db.connect() as connection:
        channels.close_channel(connection, shop, "official_read", "授权商品读取正常")
        connection.execute(
            "UPDATE readiness_checks SET result='通过', evidence=?, checked_at=? WHERE shop_id=? AND check_item=2",
            (f"成功读取商品 {product}：{primary} 个主图地址、{detail} 个详情图地址。", db.now(), shop))
        connection.execute(
            "UPDATE readiness_checks SET result='通过', evidence=?, checked_at=? WHERE shop_id=? AND check_item=1",
            (f"官方接口返回标题、主图与详情图字段；样本商品 {product}。", db.now(), shop))
        db.log(connection, shop, "official_read", "授权读取探测", "成功", detail=f"主图 {primary} / 详情图 {detail}")
    return jsonify(ok=True, product_id=product, primary=primary, detail=detail)


# ------------------------------------------------------------------ 即梦
@bp.get("/api/jimeng")
def jimeng_state_api():
    from . import jimengflow

    with db.connect() as connection:
        return jsonify(jimengflow.state(connection))


@bp.post("/api/jimeng/settings")
def jimeng_settings_api():
    payload = json_payload()
    from . import jimengflow

    with db.connect() as connection:
        try:
            state = jimengflow.save_settings(connection, payload.get("canvas_id"), payload.get("model_id"))
        except Exception as error:
            return jsonify(error=str(error)), 400
    return jsonify(ok=True, jimeng=state)


@bp.post("/api/jimeng/verify")
def jimeng_verify_api():
    json_payload()
    from . import jimengflow

    with db.connect() as connection:
        try:
            state = jimengflow.verify(connection)
        except Exception as error:
            return jsonify(error=str(error)), 409
    return jsonify(ok=True, jimeng=state)


@bp.post("/api/jimeng/discover")
def jimeng_discover_api():
    json_payload()
    from . import jimengflow

    try:
        return jsonify(jimengflow.discover())
    except Exception as error:
        return jsonify(error=str(error)), 409


@bp.post("/api/tasks/<task_id>/jimeng/approve")
def jimeng_approve(task_id):
    payload = json_payload()
    points, quote_id = payload.get("points"), payload.get("quote_id")
    if type(points) is not int or points < 0 or not isinstance(quote_id, str):
        return jsonify(error="请选择报价对应的积分上限。"), 400
    from . import jimengflow

    with db.connect() as connection:
        ok, message = jimengflow.approve(connection, task_id, points, quote_id)
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.post("/api/tasks/<task_id>/jimeng/recheck")
def jimeng_recheck(task_id):
    json_payload()
    from . import jimengflow

    with db.connect() as connection:
        ok, message = jimengflow.recheck(connection, task_id)
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.post("/api/seedance/settings")
def seedance_settings():
    payload = json_payload()
    api_key = str(payload.get("api_key") or "").strip()
    model = str(payload.get("model") or "").strip()
    if not re.fullmatch(r"[!-~]{8,512}", api_key):
        return jsonify(error="请填写火山方舟 API Key。"), 400
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{1,127}", model):
        return jsonify(error="请填写已开通的模型 ID 或推理接入点 ID。"), 400
    try:
        flow.save_ark_settings(api_key, model)
    except flow.WorkflowError as error:
        return jsonify(error=str(error)), 503
    return jsonify(ok=True)


@bp.post("/api/publishers/settings")
def publisher_settings():
    payload = json_payload()
    publish_url = str(payload.get("publish_url") or "").strip()
    status_url = str(payload.get("status_url") or "").strip()
    token = str(payload.get("token") or "").strip()
    if not flow.guanghe_service_origin(publish_url):
        return jsonify(error="请填写有效的 HTTPS 发布接口地址。"), 400
    if status_url and not flow.guanghe_service_origin(status_url):
        return jsonify(error="请填写有效的 HTTPS 回查接口地址。"), 400
    try:
        flow.save_encrypted_settings("guanghe", "内容运营中台 发布服务", {
            "publish_url": publish_url, "status_url": status_url, "token": token})
    except (flow.WorkflowError, OSError) as error:
        return jsonify(error=str(error)), 503
    return jsonify(ok=True, configured=bool(flow.publisher("guanghe")))


# ------------------------------------------------------------------ 浏览器扩展桥接
@bp.post("/api/rpa/heartbeat")
def rpa_heartbeat():
    payload = request.get_json(silent=True) or {}
    engine.rpa_heartbeat(str(payload.get("client") or "extension")[:60],
                         str(payload.get("version") or "")[:20])
    with db.connect() as connection:
        queued = connection.execute("SELECT COUNT(*) FROM rpa_queue WHERE status='queued'").fetchone()[0]
    return jsonify(ok=True, online=True, queued=queued, rpa=engine.rpa_info(),
                   expected_version=const.EXTENSION_MIN_VERSION,
                   shops=[{"shop_id": row["shop_id"], "label": row["label"]}
                          for row in _connect_rows("SELECT shop_id, label FROM shops ORDER BY created_at")])


def _connect_rows(statement):
    with db.connect() as connection:
        return [dict(row) for row in connection.execute(statement)]


@bp.get("/api/rpa/info")
def rpa_info_view():
    """只读：当前执行端在线状态与版本（不写心跳，避免把测试脚本的版本号写进去）。"""
    return jsonify(rpa=engine.rpa_info(), expected_version=const.EXTENSION_MIN_VERSION)


@bp.get("/api/rpa/next")
def rpa_next():
    shop = request.args.get("shop_id") or None
    client = request.args.get("client") or "extension"
    # lane=image/video/main/soutui/guanghe：执行端按业务分道领取（2026-12-12）
    lane = (request.args.get("lane") or "").strip().lower() or None
    # exclude_products：别的通道正在跑的商品先别派，避免两个坑位同时开同一商品页
    exclude = [item for item in (request.args.get("exclude_products") or "").split(",") if item.strip()]
    with db.connect() as connection:
        item = engine.claim_rpa(connection, client, shop, lane=lane, exclude_products=exclude,
                               exact_images=request.args.get("exact_images") == "1",
                               trend_binding=request.args.get("trend_binding") == "1",
                               trend_precise=request.args.get("trend_precise") == "1")
        if item is None:
            return jsonify(item=None, queued=0)
    base = request.host_url.rstrip("/")
    payload = item["payload"]
    for key in ("video_url", "cover_url", "package_url"):
        if payload.get(key):
            payload[key] = base + payload[key]
    payload.pop("workdir", None)
    return jsonify(item={"rpa_id": item["rpa_id"], "task_id": item["task_id"], "action": item["action"],
                         "shop_id": item["shop_id"], "payload": payload})


@bp.post("/api/rpa/<rpa_id>/result")
def rpa_result(rpa_id):
    if (request.content_length or 0) > 1024 * 1024:
        LOGGER.info("RPA 结果回传 %s：%.1f MB", rpa_id[:10],
                    request.content_length / 1024 / 1024)
    payload = json_payload(allow_any_origin=True)
    with db.connect() as connection:
        ok, message = engine.finish_rpa(connection, rpa_id, payload)
    engine.wake()
    return (jsonify(ok=True, message=message) if ok else jsonify(error=message)), (200 if ok else 409)


@bp.get("/api/alerts")
def alerts_view():
    with db.connect() as connection:
        records = rows(connection.execute("SELECT * FROM alerts ORDER BY created_at DESC LIMIT 100"))
    return jsonify(alerts=records)


@bp.post("/api/alerts/<alert_id>/ack")
def ack_alert(alert_id):
    json_payload()
    with db.connect() as connection:
        changed = connection.execute("UPDATE alerts SET acked_at=? WHERE alert_id=?", (db.now(), alert_id)).rowcount
    if not changed:
        return jsonify(error="告警不存在。"), 404
    return jsonify(ok=True)


@bp.post("/api/alerts/ack-all")
def ack_all():
    json_payload()
    with db.connect() as connection:
        connection.execute("UPDATE alerts SET acked_at=? WHERE acked_at IS NULL", (db.now(),))
    return jsonify(ok=True)
