"""视频仓库：所有生成的短视频集中登记，并按「坑位」批量发布。

坑位（target）：
  - main    千牛主图视频位（扩展 attach_basic_video）
  - soutui  搜推素材位（扩展 soutui_video：素材中心 → 发布素材 ▾ → 发视频 → 抽屉上传 → 确认）
  - guanghe 光合「发视频」（扩展 content_publish form=video）

表：
  video_assets(video_id, run_id, product_id, idx, path, archive_dir, source, prompt, created_at)
  video_targets(video_id, target, status, rpa_id, message, updated_at)
"""

from __future__ import annotations

import json
import re
import sqlite3
import stat
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from . import db
from .localfiles import VIDEO_EXT

TARGETS = ("main", "soutui", "guanghe")
TARGET_LABEL = {"main": "主图视频位", "soutui": "搜推素材位", "guanghe": "光合视频"}
TARGET_SUPPORTED = {"main": True, "soutui": True, "guanghe": True}
SOURCE_LABEL = {"local_import": "本地导入", "video_flywheel": "视频飞轮", "jimeng": "即梦"}
RETRYABLE_TARGETS = {"idle", "failed", "cancelled", "checked", "unsupported",
                     "available", "pending_attach"}
MAIN_VIDEO_CAPACITY = 5
# 「续传/补挂」只在最近一次上传后短时间内可信：素材库副本被清理或改名后，
# 继续按文件名去找会永远找不到，于是每次都跳过上传、永远卡在等审核
# （2026-12-12 实测：商品 1096514734143 五个空位，一次都没真正上传过）。
MAIN_VIDEO_RESUME_HOURS = 2
TARGET_ROWS = """SELECT t.*, q.status AS queue_status, q.result AS receipt, q.payload AS payload
    FROM video_targets t LEFT JOIN rpa_queue q ON q.rpa_id=t.rpa_id"""
PRODUCT_ID = re.compile(r"[0-9]{6,20}")


def ensure_tables(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS video_assets (
            video_id TEXT PRIMARY KEY,
            run_id TEXT DEFAULT '', product_id TEXT DEFAULT '', idx INTEGER DEFAULT 0,
            path TEXT DEFAULT '', archive_dir TEXT DEFAULT '',
            source TEXT DEFAULT 'jimeng', prompt TEXT DEFAULT '',
            note TEXT DEFAULT '', poster TEXT DEFAULT '', created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS video_targets (
            video_id TEXT, target TEXT, status TEXT DEFAULT '', rpa_id TEXT DEFAULT '',
            message TEXT DEFAULT '', updated_at TEXT, work_id TEXT DEFAULT '',
            published_at TEXT DEFAULT '',
            PRIMARY KEY (video_id, target)
        );
        CREATE TABLE IF NOT EXISTS video_batches (
            batch_id TEXT PRIMARY KEY, shop_id TEXT DEFAULT '', name TEXT DEFAULT '',
            source TEXT DEFAULT '', note TEXT DEFAULT '', created_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_video_assets_product ON video_assets (product_id);
        CREATE INDEX IF NOT EXISTS idx_video_assets_path ON video_assets (path);
    """)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(video_assets)")}
    for name, definition in (("poster", "TEXT DEFAULT ''"),
                             # 本地导入的视频不属于买家秀批次，需要自己记店铺
                             ("shop_id", "TEXT DEFAULT ''"),
                             ("title", "TEXT DEFAULT ''"),
                             ("caption", "TEXT DEFAULT ''"),
                             ("topics", "TEXT DEFAULT '[]'"),
                             ("batch_id", "TEXT DEFAULT ''")):
        if name not in columns:
            connection.execute(f"ALTER TABLE video_assets ADD COLUMN {name} {definition}")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_video_assets_batch ON video_assets (batch_id)")
    target_columns = {row["name"] for row in connection.execute("PRAGMA table_info(video_targets)")}
    if "work_id" not in target_columns:
        connection.execute("ALTER TABLE video_targets ADD COLUMN work_id TEXT DEFAULT ''")
    if "published_at" not in target_columns:
        connection.execute("ALTER TABLE video_targets ADD COLUMN published_at TEXT DEFAULT ''")


def backfill_work_ids(connection):
    """历史行补齐作品 ID：只在独立读写调用里跑，不能塞进 ensure_tables（发布事务内会撞锁）。"""
    try:
        connection.execute(
            """UPDATE video_targets SET work_id = COALESCE((
                   SELECT TRIM(CAST(json_extract(q.result, '$.facts.work_id') AS TEXT))
                   FROM rpa_queue q WHERE q.rpa_id=video_targets.rpa_id), '')
               WHERE target='guanghe' AND COALESCE(work_id,'')='' AND COALESCE(rpa_id,'')<>''
                 AND EXISTS (SELECT 1 FROM rpa_queue q WHERE q.rpa_id=video_targets.rpa_id
                   AND json_valid(q.result)
                   AND COALESCE(json_extract(q.result,'$.facts.work_id'),'')<>'')""")
    except sqlite3.OperationalError:
        pass
    # 更早的回采记录只在 message 里写「回采：审核通过（作品 xxx）」，没有队列回执可查；
    # 能从文字里唯一解析出作品号时，也补进独立字段。
    rows = connection.execute(
        "SELECT video_id, message FROM video_targets WHERE target='guanghe'"
        " AND COALESCE(work_id,'')='' AND message LIKE '%作品%'").fetchall()
    for row in rows:
        found = re.search(r"(?:光合作品|作品)\s*([0-9]{6,})", str(row["message"] or ""))
        if found:
            connection.execute(
                "UPDATE video_targets SET work_id=? WHERE video_id=? AND target='guanghe'",
                (found.group(1), row["video_id"]))
    # 历史光合发布时间：原发布任务队列的完成时间就是平台回执写入时间；
    # 该列只在首次发布成功时写，回采/审核状态变化不会再动它。
    try:
        connection.execute(
            """UPDATE video_targets SET published_at = COALESCE((
                   SELECT q.updated_at FROM rpa_queue q WHERE q.rpa_id=video_targets.rpa_id), '')
               WHERE target='guanghe' AND status='published'
                 AND COALESCE(published_at,'')='' AND COALESCE(rpa_id,'')<>''
                 AND EXISTS (SELECT 1 FROM rpa_queue q WHERE q.rpa_id=video_targets.rpa_id
                   AND q.status='done')""")
    except sqlite3.OperationalError:
        pass


BATCH_STATUS_GROUPS = {
    "published": {"done", "submitted", "published"},
    "failed": {"failed", "rejected"},
    "deleted": {"deleted"},
    "gone": {"gone"},
    "active": {"queued", "running", "pending_attach", "waiting_review", "review",
               "occupied", "available", "full"},
}


def _batch_clock():
    """批次名称里的北京时间（数据库时间戳仍统一用 db.now 的 UTC）。"""
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")


def create_batch(connection, *, shop_id="", name="", source="", note="", batch_id=""):
    """建一个视频任务批次；同名不合并（同日可跑多批），返回 batch_id。"""
    ensure_tables(connection)
    bid = str(batch_id or "").strip() or f"vb-{uuid4().hex[:12]}"
    title = str(name or "").strip() or (
        f"{SOURCE_LABEL.get(str(source or ''), str(source or '视频批次'))} · {_batch_clock()}")
    connection.execute(
        "INSERT OR IGNORE INTO video_batches (batch_id, shop_id, name, source, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (bid, str(shop_id or ""), title[:120], str(source or "")[:40],
         str(note or "")[:300], db.now()))
    return bid


def _empty_batch_summary():
    return {
        "videos": 0, "tasks": 0, "published": 0, "failed": 0, "active": 0,
        "review": 0, "deleted": 0, "gone": 0, "idle": 0,
        "targets": {target: {"label": TARGET_LABEL[target], "total": 0, "counts": {},
                             "published": 0, "failed": 0, "active": 0,
                             "review": 0, "deleted": 0, "gone": 0, "idle": 0}
                    for target in TARGETS},
    }


def _batch_summary(connection, batch_id):
    """一个批次的视频数与三坑位任务汇总；状态永远从 video_targets 实时统计。"""
    summary = _empty_batch_summary()
    if str(batch_id or ""):
        where, params = "a.batch_id=?", (str(batch_id),)
    else:
        where, params = "COALESCE(a.batch_id,'')=''", ()
    summary["videos"] = int(connection.execute(
        f"SELECT COUNT(*) FROM video_assets a WHERE {where}", params).fetchone()[0])
    rows = connection.execute(
        "SELECT t.target, t.status, COUNT(*) AS n FROM video_targets t"
        " JOIN video_assets a ON a.video_id=t.video_id"
        f" WHERE {where} GROUP BY t.target, t.status", params).fetchall()
    for row in rows:
        target = str(row["target"] or "")
        if target not in summary["targets"]:
            continue
        status = str(row["status"] or "")
        count = int(row["n"] or 0)
        item = summary["targets"][target]
        item["total"] += count
        item["counts"][status] = count
        bucket = next((name for name, values in BATCH_STATUS_GROUPS.items() if status in values), "idle")
        item[bucket] += count
        summary[bucket] += count
        summary["tasks"] += count
    return summary


def list_batches(connection, *, shop_id="", limit=100):
    """视频仓库的批次台账（按创建时间倒序）；不按店铺过滤时返回全部。"""
    ensure_tables(connection)
    where = " WHERE shop_id=?" if str(shop_id or "") else ""
    params = [str(shop_id)] if str(shop_id or "") else []
    rows = connection.execute(
        "SELECT * FROM video_batches" + where + " ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (*params, int(limit))).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item.update(_batch_summary(connection, item["batch_id"]))
        result.append(item)
    return result


def unbatched_summary(connection):
    """历史视频 / 未挂批次的视频汇总，仓库里显示成「未分批」。"""
    ensure_tables(connection)
    item = _batch_summary(connection, "")
    item.update({"batch_id": "", "name": "未分批", "source": "", "shop_id": "",
                 "note": "历史视频或没有创建批次的视频", "created_at": ""})
    return item


def register(connection, *, path, run_id="", product_id="", idx=0, archive_dir="",
             source="jimeng", prompt="", note="", video_id="", poster="", shop_id="",
             title="", caption="", topics=(), batch_id=""):
    """登记一条视频（同一 path 只登记一次）。返回 video_id。"""
    ensure_tables(connection)
    text = str(path or "")
    existing = connection.execute(
        "SELECT video_id FROM video_assets WHERE path=?", (text,)).fetchone()
    if existing:
        if poster:
            connection.execute("UPDATE video_assets SET poster=? WHERE video_id=? AND poster=''",
                               (str(poster), str(existing["video_id"])))
        if product_id:
            connection.execute(
                "UPDATE video_assets SET product_id=?, shop_id=COALESCE(NULLIF(shop_id,''), ?)"
                " WHERE video_id=? AND COALESCE(product_id,'')=''",
                (str(product_id), str(shop_id or ""), str(existing["video_id"])))
        if batch_id:
            connection.execute(
                "UPDATE video_assets SET batch_id=? WHERE video_id=?"
                " AND COALESCE(batch_id,'')=''", (str(batch_id), str(existing["video_id"])))
        return str(existing["video_id"])
    vid = video_id or f"vid-{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO video_assets (video_id, run_id, product_id, idx, path, archive_dir,"
        " source, prompt, note, poster, created_at, shop_id, title, caption, topics, batch_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (vid, str(run_id or ""), str(product_id or ""), int(idx or 0), text,
         str(archive_dir or ""), str(source or "jimeng"), str(prompt or "")[:500],
         str(note or "")[:200], str(poster or ""), db.now(), str(shop_id or ""),
         str(title or "")[:60], str(caption or "")[:1000],
         json.dumps([str(item) for item in (topics or [])][:10], ensure_ascii=False),
         str(batch_id or "")))
    for target in TARGETS:
        connection.execute(
            "INSERT OR IGNORE INTO video_targets (video_id, target, status, rpa_id, message,"
            " updated_at) VALUES (?, ?, 'idle', '', '', ?)", (vid, target, db.now()))
    return vid


def set_target(connection, video_id, target, status, rpa_id="", message="", work_id="",
               published_at=None):
    if published_at is None and str(status) in ("queued", "idle"):
        # 重新排队/退回重试意味着之前的发布记录失效，首次发布时间也必须清空。
        published_at = ""
    existing = connection.execute(
        "SELECT published_at FROM video_targets WHERE video_id=? AND target=?",
        (video_id, target)).fetchone()
    # None = 保留原发布时间（回采状态变化不能改首次发布时间）；"" = 重试/重新排队前清空。
    keep_published = (str(existing["published_at"] or "") if existing is not None else ""
                      ) if published_at is None else str(published_at or "")
    connection.execute(
        "INSERT INTO video_targets (video_id, target, status, rpa_id, message, updated_at,"
        " work_id, published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(video_id, target) DO UPDATE SET"
        " status=excluded.status, rpa_id=excluded.rpa_id, message=excluded.message,"
        " updated_at=excluded.updated_at, work_id=excluded.work_id,"
        " published_at=excluded.published_at",
        (video_id, target, status, rpa_id or "", str(message or "")[:300], db.now(),
         str(work_id or "").strip(), keep_published))


def _json_object(value):
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _main_slot_outcome(facts, message):
    if facts.get("slot_full") is True:
        return "full", message or "主图视频位已满（5/5）"
    if facts.get("already_attached_exact") is True or not facts.get("already_attached"):
        return "done", message
    # 旧版把有视频的商品一律跳过，从回执里的显示数量恢复可追加状态。
    slot = facts.get("slot")
    count = str(slot.get("cell_text") or "").strip() if isinstance(slot, dict) else ""
    if re.fullmatch(r"[0-9]{1,2}", count):
        occupied = int(count)
        if occupied >= MAIN_VIDEO_CAPACITY:
            return "full", f"主图视频位已满（已占 {occupied}/{MAIN_VIDEO_CAPACITY}）"
        return "available", f"主图视频位已占 {occupied}/{MAIN_VIDEO_CAPACITY}，可再次提交追加"
    return "available", "主图视频位已有视频，再次提交时会重新检查剩余空位"


def _main_resume_evidence(row, filename):
    receipt = _json_object(row["receipt"])
    facts = receipt.get("facts")
    facts = facts if isinstance(facts, dict) else {}
    previous = _json_object(row["payload"])
    covers = previous.get("upload_covers") or receipt.get("upload_covers") or facts.get("upload_covers") or []
    covers = [cover for cover in covers if isinstance(cover, str)] if isinstance(covers, list) else []
    title = str(previous.get("upload_title") or receipt.get("upload_title") or facts.get("upload_title") or "")
    card_key = str(previous.get("upload_card_key") or receipt.get("upload_card_key") or facts.get("upload_card_key") or "")
    if not title:
        # 旧回执只保存了上传请求的片段。提取千牛实际使用的标题，原文件名可能已被平台截短。
        frames = facts.get("recorded")
        for frame in frames if isinstance(frames, list) else []:
            calls = frame.get("calls") if isinstance(frame, dict) else None
            for call in calls if isinstance(calls, list) else []:
                if not isinstance(call, dict) or "/h5/mtop.taobao.seller.content.video.publish/" not in str(call.get("url", "")):
                    continue
                body = urllib.parse.unquote_plus(str(call.get("body", "")))
                match = re.search(r'\\"title\\"\s*:\s*\\"([^"\\]{1,80})\\"', body)
                if match and Path(filename).stem.casefold().startswith(match[1].casefold()):
                    return {"upload_title": match[1], "upload_covers": covers, "upload_card_key": card_key}
    return {"upload_title": title, "upload_covers": covers, "upload_card_key": card_key}


def _target_info(row):
    """用执行回执区分已提交、待核对以及可安全重试的任务。"""
    target = row["target"]
    status, message = row["status"], row["message"]
    queue_status = row["queue_status"]
    payload = _json_object(row["payload"])
    receipt = _json_object(row["receipt"])
    work_id = str(row["work_id"] or "").strip()
    facts = receipt.get("facts") if isinstance(receipt.get("facts"), dict) else {}
    work_id = work_id or str(facts.get("work_id") or "").strip()
    if not work_id:
        found = re.search(r"光合作品\s*([0-9]{6,})", str(message or ""))
        work_id = found.group(1) if found else ""
    resume_uploaded = target == "main" and payload.get("resume_uploaded") is True
    # 续传有时效：超过 MAIN_VIDEO_RESUME_HOURS 就不再按旧素材找，改为重新上传
    resume_fresh = True
    if row["updated_at"]:
        try:
            age = datetime.now() - datetime.fromisoformat(str(row["updated_at"]))
            resume_fresh = age.total_seconds() < MAIN_VIDEO_RESUME_HOURS * 3600
        except (ValueError, TypeError):
            resume_fresh = True
    next_review_at = None
    if queue_status == "claimed":
        status, message = "running", "执行端已接单"
    elif target == "main" and queue_status == "waiting_review":
        status = "waiting_review"
        message = str(receipt.get("message") or "视频素材等待千牛审核")
        next_review_at = payload.get("next_review_at")
    elif queue_status == "cancelled":
        status, message = "cancelled", "排队已取消"
    elif queue_status in ("done", "failed"):
        state = receipt.get("state")
        facts = receipt.get("facts")
        facts = facts if isinstance(facts, dict) else {}
        injected = facts.get("injected")
        may_have_uploaded = (resume_uploaded or facts.get("upload_completed") is True or
                             (isinstance(injected, dict) and injected.get("ok") is True))
        legacy_pending = (receipt.get("error_type") in ("waiting_human_pick", "attach_upload_pending")
                          and may_have_uploaded)
        diagnostic = (payload.get("inspect_only") is True or
                      (target == "soutui" and payload.get("confirm") is False) or
                      (target == "guanghe" and payload.get("do_submit") is False))
        message = str(receipt.get("message") or "")
        if facts.get("submitted") is True or state in ("submitted", "published"):
            status = "submitted"
        elif diagnostic and queue_status == "done":
            status = "checked"
        elif target == "main" and state == "ok":
            status, message = _main_slot_outcome(facts, message)
        elif target == "main" and (state == "pending_attach" or legacy_pending):
            status = "pending_attach"
            if state != "pending_attach" or not message:
                message = "文件已交给千牛，待在视频空间核对并补挂"
        elif target == "main" and state == "review_rejected":
            status, message = "rejected", message or "千牛视频素材审核未通过"
        elif state in ("needs_review", "needs_human_pick") or not state or queue_status == "done":
            status, message = "review", message or "执行回执待核对"
        else:
            status, message = "failed", message or "执行失败，可重试"
    elif not queue_status and row["rpa_id"] and status in ("queued", "running"):
        status, message = "review", "找不到原队列记录，请先核对"
    # 回采确认过「已发布」的坑位，不再被执行回执覆盖回 submitted
    # （视频发布后回执只有「已提交」，真实状态要靠 sync_video_guanghe.py 回采写入）
    if str(row["status"] or "") == "published":
        status = "published"
        message = (f"光合作品 {work_id}" if work_id
                   else (message or "已发布（回采确认）"))
    elif status == "submitted" and work_id:
        # 发布回执已拿到作品 ID，状态说明直接给作品号，不再把整段调试步骤摆到列表里
        message = f"光合作品 {work_id}"
    # 2026-12-24 用户要看「发光合用的标题」：就是那条发布任务里实际带出去的标题
    task_block = payload.get("task") if isinstance(payload.get("task"), dict) else {}
    submitted_title = str(payload.get("title") or task_block.get("title") or "")[:60]
    return {
        "status": status, "rpa_id": row["rpa_id"], "message": message,
        "work_id": work_id,
        "published_at": str(row["published_at"] or ""),
        "updated_at": row["updated_at"], "supported": TARGET_SUPPORTED.get(target, False),
        "label": TARGET_LABEL.get(target, ""), "can_publish": status in RETRYABLE_TARGETS,
        "next_review_at": next_review_at,
        # 2026-12-24 用户要看「发光合用的标题」：那条发布任务里实际带出去的标题
        "title": submitted_title,
        "resume_uploaded": resume_fresh and (
            status == "pending_attach" or (resume_uploaded and status in ("failed", "cancelled"))),
    }


def list_videos(connection, limit=200, batch_id=None):
    ensure_tables(connection)
    key = str(batch_id or "").strip()
    where, params = "", []
    if key in ("none", "__none__"):
        where = " WHERE COALESCE(batch_id,'')=''"
    elif key:
        where = " WHERE batch_id=?"
        params.append(key)
    rows = connection.execute(
        "SELECT * FROM video_assets" + where + " ORDER BY created_at DESC LIMIT ?",
        (*params, int(limit))).fetchall()
    targets = {}
    video_ids = [row["video_id"] for row in rows]
    if video_ids:
        marks = ",".join("?" for _ in video_ids)
        for row in connection.execute(
                TARGET_ROWS + f" WHERE t.video_id IN ({marks})", video_ids):
            targets.setdefault(row["video_id"], {})[row["target"]] = _target_info(row)
    out = []
    root = Path(db.DATA).resolve().parent
    for row in rows:
        item = dict(row)
        path = str(item.get("path") or "")
        local = path.split(":", 1)[1] if path.startswith("local:") else path
        candidate = Path(local)
        # 列表只显示路径与大小。避免在共享盘上为每条记录重复解析路径和查询属性。
        full = (candidate if candidate.is_absolute() else (root / local).resolve()) if local else None
        try:
            info = full.stat() if full else None
        except OSError:
            info = None
        item["exists"] = bool(info and stat.S_ISREG(info.st_mode))
        item["size_kb"] = int(info.st_size / 1024) if item["exists"] else 0
        item["name"] = full.name if full else ""
        if path.startswith("local:"):
            item["url"] = f"/api/buyershow/image?key={path}"
        elif item["exists"]:
            # 本地导入的视频：直接走本地文件代理（支持 Range）
            item["url"] = f"/api/materials/local/file?path={urllib.parse.quote(str(full), safe='')}"
        else:
            item["url"] = ""
        item["manually_titled"] = bool(str(item.get("title") or ""))
        poster = str(item.get("poster") or "")
        if not poster and item.get("run_id") and item.get("product_id"):
            # 没存封面就用该篇的第一张成图当封面
            row = connection.execute(
                "SELECT image_keys FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
                (item["run_id"], item["product_id"], int(item.get("idx") or 0))).fetchone()
            if row is not None:
                try:
                    keys = json.loads(row["image_keys"] or "[]")
                except ValueError:
                    keys = []
                if keys:
                    poster = str(keys[0])
        item["poster_url"] = (f"/api/buyershow/image?key={poster}"
                             if str(poster).startswith("local:") else "")
        item["targets"] = {target: targets.get(item["video_id"], {}).get(target, {
            "status": "idle", "supported": TARGET_SUPPORTED[target],
            "label": TARGET_LABEL[target], "rpa_id": "", "message": "", "can_publish": True})
            for target in TARGETS}
        out.append(item)
    return out


def sync_from_posts(connection):
    """把 buyershow_posts 里已生成的视频补登记进仓库（幂等）。"""
    ensure_tables(connection)
    added = 0
    rows = connection.execute(
        "SELECT p.run_id, p.product_id, p.idx, p.video_key, p.video_archive_dir, p.video_prompt"
        " FROM buyershow_posts p LEFT JOIN video_assets v ON v.path=p.video_key"
        " WHERE p.video_key<>'' AND (v.video_id IS NULL OR"
        " (COALESCE(v.product_id,'')='' AND p.product_id<>''))").fetchall()
    for row in rows:
        before = connection.total_changes
        register(connection, path=row["video_key"], run_id=row["run_id"],
                 product_id=row["product_id"], idx=int(row["idx"] or 0),
                 archive_dir=row["video_archive_dir"] or "",
                 prompt=row["video_prompt"] or "", note="来自买家秀")
        if connection.total_changes > before:
            added += 1
    return added


PRODUCT_ID_IN_NAME = re.compile(r"(?<![0-9])([0-9]{6,20})(?![0-9])")


def product_from_name(name: str) -> str:
    """从文件名里猜商品 ID（形如 979734579639-p1.mp4 → 979734579639）。猜不到返回空。"""
    match = PRODUCT_ID_IN_NAME.search(Path(str(name or "")).name)
    return match.group(1) if match else ""


def match_local_names(connection, names, shop_id="", day=""):
    """按文件名里的款号匹配商品 ID。

    2026-12-31：本地导入的一批视频里，同一个款号经常对应 2–5 个商品，旧接口只返回
    「请手选」文字、不提供选择入口，66 条一对多时按钮看起来就像没反应。
    唯一命中直接填；一对多按视频飞轮同一套规则预选：近 7 日 GMV 最高，
    没有 GMV 时取视频仓库最近发过的商品，再没有就取商品 ID 最小的；
    候选明细全部返回，前端下拉可改选（包含「没有 GMV 依据、按 ID 兜底」的原因）。
    """
    names = [str(item or "") for item in (names or [])][:500]
    if not names:
        return []
    ensure_tables(connection)
    from . import video_flywheel

    shop = str(shop_id or "").strip()
    if shop:
        rows = connection.execute(
            "SELECT product_id, style_code FROM style_mappings WHERE shop_id=?", (shop,)).fetchall()
    else:
        rows = connection.execute("SELECT product_id, style_code FROM style_mappings").fetchall()
    by_code = {}
    for row in rows:
        code = str(row["style_code"] or "").strip().upper()
        product_id = str(row["product_id"] or "").strip()
        if code and product_id:
            by_code.setdefault(code, set()).add(product_id)
    codes = sorted(by_code, key=len, reverse=True)

    results = []
    for name in names:
        stem = str(name or "").upper()
        for suffix in (".MP4", ".MOV", ".WEBM", ".MKV", ".AVI", ".M4V"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        hit = next((code for code in codes if code in stem), "")
        ids = sorted(by_code.get(hit, set()))
        results.append({"name": name, "style_code": hit, "product_ids": ids})
    if not results:
        return results

    totals = {}
    if shop and any(len(item["product_ids"]) > 1 for item in results):
        try:
            totals, _window = video_flywheel.gmv_window(
                connection, shop, day or video_flywheel.business_day())
        except Exception:  # noqa: BLE001 - GMV 表没准备好时仍可手选，不能让匹配整条失败
            totals = {}
    for item in results:
        ids = item["product_ids"]
        if not ids:
            continue
        if len(ids) == 1:
            item.update({"suggested_product_id": ids[0], "auto_fill": True,
                         "match_reason": "款号只对一个商品",
                         "candidates": [{"product_id": ids[0],
                                         "gmv": str(totals.get(ids[0]) or "")}]})
            continue
        chosen, reason, candidates = video_flywheel.pick_product(connection, ids, totals)
        item.update({
            "suggested_product_id": chosen,
            "auto_fill": True,
            "match_reason": reason,
            "candidates": candidates,
        })
    return results


def _product_title(connection, product_id, shop_id=""):
    """取商品标题（只用传进来的连接 + 文件系统，别在这条事务里再开 db.connect——
    WAL 下嵌套连接会把写锁顶住，实测报 database is locked）。

    2026-12-20：交给 copy_guard.product_title 统一挑「信息量最大」的那个标题
    （素材库只存了「百家好外套B1476H55642」这种时，聚水潭那份长标题更好用）。
    """
    try:
        from . import copy_guard
        return copy_guard.product_title(str(product_id), str(shop_id or ""), connection, fresh=True)
    except Exception:  # noqa: BLE001 - 兜底失败就当没有标题
        return ""


def _auto_copy(connection, product_id, shop_id, index=0, used_titles=None):
    """给本地导入的视频准备「标题 / 描述 / 话题」。

    两级兜底，和发图文同一套口径：
      1. 该商品有买家秀篇 → 直接复用它的文案（同一商品图文/视频说法一致）；
      2. 没有就本地文案生成器（copy_writer）：按商品标题画像出几条，按序号轮换。

    2026-12-24 用户反馈「光合标题重复率太高、内容也重复」：原来 index 恒等于 0
    （视频飞轮每次只把 1 个文件交给 import_local），所以同一个商品的十几条视频
    全都拿 variants[0] —— 10 条视频同一个「光合标题」、同一段正文。
    现在 index 传「这个商品已有几条视频」，并且优先避开 used_titles 里用过的标题。
    """
    from . import copy_writer, scene_planner

    used = {str(item) for item in (used_titles or ()) if str(item).strip()}

    def pick(variants):
        """从 index 位开始轮，先挑没被这个商品用过的标题；都被用过就按 index 取。"""
        if not variants:
            return {}
        start = int(index or 0) % len(variants)
        for item in list(variants[start:]) + list(variants[:start]):
            title = str(item.get("title") or "")[:30]
            if title and title not in used:
                return item
        return variants[start]

    rows = connection.execute(
        "SELECT copies FROM buyershow_items WHERE product_id=? AND COALESCE(copies,'') NOT IN ('','[]')"
        " ORDER BY updated_at DESC LIMIT 1", (str(product_id),)).fetchone()
    if rows is not None:
        try:
            copies = json.loads(rows["copies"] or "[]")
        except ValueError:
            copies = []
        if copies:
            item = pick(copies)
            picked_title = str(item.get("title") or "")[:30]
            # 2026-12-25 运营：「光合出片标题和内容同款怎么还是全都重复的」。
            # 1108320202194 的买家秀 copies 只有 1 条 → pick() 每次都回调这一条（used 里已经有它），
            # 22 条视频同一个标题同一段正文。买家秀文案用完/只有一条时改走本地生成器换一组新的。
            if picked_title and picked_title not in used:
                return {"title": picked_title,
                        "body": str(item.get("body") or "")[:1000],
                        "topics": [str(tag) for tag in (item.get("topics") or [])][:10],
                        "from": "买家秀文案"}
    title = _product_title(connection, product_id, shop_id)
    profile = scene_planner.profile_from_title(title or "")
    # 变体数量跟着「这个商品已经有几条视频」长：一条商品 12 个视频就出 12 条变体，
    # 免得轮一圈又撞回用过的标题（原来只出 3 条，第 4 条视频开始就复读）
    pool = max(6, min(24, int(index or 0) + 6))
    variants = copy_writer.write(profile, [], pool, seed=f"video|{product_id}")
    item = pick(variants)
    return {"title": str(item.get("title") or "素材展示")[:30],
            "body": str(item.get("body") or "商品素材展示")[:1000],
            "topics": [str(tag) for tag in (item.get("topics") or [])][:10],
            "from": "本地文案生成"}


def import_local(connection, items, shop_id="", default_title="", default_caption="",
                 source="local_import", batch_id="", batch_name=""):
    """把本地视频批量登记进仓库（只登记路径，不复制文件）。

    items: [{path, product_id?, title?, caption?}]；product_id 由前端从文件名解析，解析不到必须手填。
    source：来源标记（本地导入 = local_import，视频飞轮自动扫进来的 = video_flywheel），
    视频仓库页面按它显示来源、也方便筛。
    """
    from . import const

    ensure_tables(connection)
    shop = str(shop_id or const.DEFAULT_SHOP)
    imported, skipped = [], []
    batch_id = str(batch_id or "").strip()
    owned_batch = False
    for index, item in enumerate(items or []):
        if not isinstance(item, dict):
            skipped.append({"path": "", "reason": "导入条目缺少文件路径"})
            continue
        path = Path(str(item.get("path") or "").strip())
        product_id = str(item.get("product_id") or "").strip() or product_from_name(path.name)
        if not path.is_absolute() or not path.is_file():
            skipped.append({"path": str(path), "reason": "文件不存在或不是绝对路径"})
            continue
        if path.suffix.lower() not in VIDEO_EXT:
            skipped.append({"path": str(path), "reason": "不是视频文件"})
            continue
        if not PRODUCT_ID.fullmatch(product_id):
            skipped.append({"path": str(path), "reason": "没有商品 ID（文件名解析不到，也没手填）"})
            continue
        if not batch_id:
            batch_id = create_batch(
                connection, shop_id=shop, source=str(source or "local_import"),
                name=batch_name, note=f"导入 {len(items)} 条视频")
            owned_batch = True
        # 2026-12-24：同一个商品的多条视频要轮着用不同文案（原来 index 恒为 0）
        used_titles = {str(row["title"] or "") for row in connection.execute(
            "SELECT title FROM video_assets WHERE product_id=? AND COALESCE(title,'')<>''",
            (product_id,))}
        ordinal = int(connection.execute(
            "SELECT COUNT(*) FROM video_assets WHERE product_id=?", (product_id,)).fetchone()[0])
        copy = _auto_copy(connection, product_id, shop, ordinal + index,
                          used_titles=used_titles)
        title = str(item.get("title") or "").strip() or str(default_title or "").strip() or copy["title"]
        caption = (str(item.get("caption") or "").strip() or str(default_caption or "").strip()
                   or copy["body"])
        video_id = register(connection, path=str(path), product_id=product_id, shop_id=shop,
                             source=str(source or "local_import"), note="本机导入",
                             title=title[:60], caption=caption[:1000], topics=copy["topics"],
                             batch_id=batch_id)
        association = connection.execute(
            "SELECT product_id, shop_id FROM video_assets WHERE video_id=?", (video_id,)).fetchone()
        if association["product_id"] != product_id or (association["shop_id"] and association["shop_id"] != shop):
            skipped.append({"path": str(path), "reason": "该文件已关联其他商品或店铺"})
            continue
        imported.append({"path": str(path), "product_id": product_id, "video_id": video_id,
                         "title": title[:30], "copy_from": copy.get("from", "")})
    if owned_batch and not connection.execute(
            "SELECT 1 FROM video_assets WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone():
        connection.execute("DELETE FROM video_batches WHERE batch_id=?", (batch_id,))
        batch_id = ""
    db.log(connection, shop, "local", "视频仓库 · 导入本地视频", "成功",
           detail=f"导入 {len(imported)} 条｜跳过 {len(skipped)} 条")
    return {"imported": imported, "skipped": skipped, "batch_id": batch_id}


def publish(connection, video_id, targets, link_product_id="", dry_run=False):
    """按勾选的坑位发布；返回 {queued: [...], skipped: [...]}。

    两种来源：
      - 买家秀篇（有 run_id+product_id+idx）：沿用原来的买家秀发布动作；
      - 本地导入（有 product_id 无 run_id）：直接按本地文件路径调底层入队函数，
        不再要求"必须有批次"（原来是 `raise "没有关联批次，不能自动发布"`）。
    """
    from . import const, engine

    ensure_tables(connection)
    # 同一个坑位的检查与入队使用同一个写事务，防止重复请求同时通过。
    connection.execute("BEGIN IMMEDIATE")
    row = connection.execute("SELECT * FROM video_assets WHERE video_id=?", (video_id,)).fetchone()
    if row is None:
        raise ValueError("视频不存在")
    asset = dict(row)
    targets = [str(target or "").strip() for target in targets]
    link_product_id = str(link_product_id or "").strip()
    product_id = str(asset.get("product_id") or "").strip()
    if not PRODUCT_ID.fullmatch(product_id):
        raise ValueError("这条视频没有关联有效的商品 ID（导入时请填 6–20 位数字）")
    if link_product_id and "guanghe" in targets and not PRODUCT_ID.fullmatch(link_product_id):
        raise ValueError("光合关联商品 ID 必须是 6–20 位数字")
    run_id = str(asset.get("run_id") or "").strip()
    idx = int(asset.get("idx") or 0)
    shop = str(asset.get("shop_id") or "") or str(const.DEFAULT_SHOP)
    root = Path(db.DATA).resolve().parent
    raw_path = str(asset.get("path") or "")
    local = raw_path.split(":", 1)[1] if raw_path.startswith("local:") else raw_path
    candidate = Path(local)
    video_path = candidate if candidate.is_absolute() else (root / local).resolve()
    if not video_path.is_file():
        raise ValueError(f"视频文件不见了：{video_path.name}")
    # 本地导入的没存文案时，现算一份（标题 ≤20 字、描述 ≤1000 字）
    copy = {"title": str(asset.get("title") or ""), "body": str(asset.get("caption") or ""),
            "topics": json.loads(asset.get("topics") or "[]")}
    if not run_id and (not copy["title"] or not copy["body"]):
        auto = _auto_copy(connection, product_id, shop, idx)
        copy["title"] = copy["title"] or auto["title"]
        copy["body"] = copy["body"] or auto["body"]
        copy["topics"] = copy["topics"] or auto["topics"]

    queued, skipped = [], []
    for target in targets:
        if target not in TARGETS:
            skipped.append({"target": target, "reason": "未知坑位"})
            continue
        if not TARGET_SUPPORTED.get(target):
            skipped.append({"target": target, "reason": "执行端未接入"})
            continue
        target_row = connection.execute(
            TARGET_ROWS + " WHERE t.video_id=? AND t.target=?", (video_id, target)).fetchone()
        current = _target_info(target_row) if target_row is not None else {}
        if current.get("can_publish") is False:
            skipped.append({"target": target, "reason": current["message"] or "该坑位已有执行记录，请先核对"})
            continue
        if dry_run and target == "main":
            skipped.append({"target": target, "reason": "主图视频位的自检不执行挂载"})
            continue
        rpa_id, error = None, None
        if target == "guanghe":
            if run_id:
                rpa_id, error = engine.enqueue_buyershow_guanghe_video(
                    connection, run_id, product_id, idx, dry_run=dry_run,
                    link_product_id=link_product_id)
            else:
                cover = ""
                for suffix in (".jpg", ".jpeg", ".png", ".webp"):
                    candidate_cover = video_path.with_suffix(suffix)
                    if candidate_cover.is_file():
                        cover = str(candidate_cover)
                        break
                rpa_id, error = engine.enqueue_guanghe_video_file(
                    connection, shop, product_id, str(video_path), cover_path=cover,
                    title=copy["title"][:30], caption=copy["body"], topics=copy["topics"],
                    dry_run=dry_run, link_product_id=link_product_id)
        elif target == "soutui":
            if run_id:
                rpa_id, error = engine.enqueue_soutui_video_post(
                    connection, run_id, product_id, idx, dry_run=dry_run)
            else:
                # 注意：enqueue_soutui_video 只返回 rpa_id（不返回元组）；面料检查先在这里做，拿得到原因
                error = "" if dry_run else engine.copy_block(
                    connection, shop, product_id, copy["title"][:20], copy["body"])
                if not error:
                    rpa_id = engine.enqueue_soutui_video(
                        connection, shop, product_id, str(video_path),
                        title=copy["title"][:20], caption=copy["body"], confirm=not bool(dry_run))
                    error = None
        else:
            # 续传（跳过上传）在 2026-12-12 之后不再默认启用：
            # 数字 videoId 只能从「完成上传」后平台的 seller.content.video.publish 响应里拿到，
            # 跳过上传就拿不到 ID，于是审核中的素材永远挂不上去（批量里全是这种失败）。
            # 改成每次真上传一次：慢一点、素材库会多副本，但「审核中也能挂」才成立。
            resume_uploaded = False
            evidence = _main_resume_evidence(target_row, video_path.name) if resume_uploaded else {}
            if run_id:
                rpa_id, error = engine.enqueue_buyershow_main_video(
                    connection, run_id, product_id, idx, resume_uploaded=resume_uploaded, **evidence)
            else:
                # 注意：enqueue_attach_basic_video 只返回 rpa_id
                rpa_id = engine.enqueue_attach_basic_video(
                    connection, shop, product_id, str(video_path),
                    video_name=(video_path.stem if str(product_id) in video_path.stem
                                else f"{product_id}-{video_path.stem}")[:40],
                    resume_uploaded=resume_uploaded, **evidence)
                error = None
        if not rpa_id:
            set_target(connection, video_id, target, "failed", message=str(error or "排队失败"),
                       published_at="")
            skipped.append({"target": target, "reason": str(error or "排队失败")})
            continue
        set_target(connection, video_id, target, "queued", rpa_id=rpa_id, message="已排队",
                   published_at="")
        queued.append({"target": target, "rpa_id": rpa_id})
    return {"queued": queued, "skipped": skipped}


# --------------------------------------------------------------- 光合视频状态回采
GUANGHE_WORKSPACE_URL = "https://creator.guanghe.taobao.com/page/workspace/tb"


def _guanghe_work_items(connection, video_ids=None):
    """找出「光合视频」里还没确认发布、但回执里带作品 ID 的坑位。"""
    rows = connection.execute(
        "SELECT t.video_id, t.rpa_id, t.work_id, q.result FROM video_targets t"
        " LEFT JOIN rpa_queue q ON q.rpa_id=t.rpa_id"
        # 2026-12-31 运营：审核通过后状态还会变成「审核不通过」，不能把 published 排除在回采外；
        # 只有已经删除的作品才不再回查。带 work_id 的都要能按选中重新回采。
        " WHERE t.target='guanghe' AND COALESCE(t.status,'')<>'deleted'").fetchall()
    items = []
    wanted = {str(item) for item in (video_ids or []) if str(item)}
    for row in rows:
        if wanted and str(row["video_id"]) not in wanted:
            continue
        try:
            receipt = json.loads(row["result"] or "{}")
        except ValueError:
            continue
        facts = receipt.get("facts") if isinstance(receipt.get("facts"), dict) else {}
        work_id = str(row["work_id"] or "") or str(facts.get("work_id") or "")
        if work_id:
            items.append({"video_id": row["video_id"], "work_id": work_id})
    return items


def guanghe_sync_enqueue(connection, shop_id="", video_ids=None):
    """把待确认的光合视频作品 ID 交给执行端回采。返回 {rpa_id, works, videos}。"""
    ensure_tables(connection)
    text_shop = str(shop_id or "").strip()
    if not text_shop:
        # 扩展是按 shop 轮询任务的，shop_id 空会导致它领不到这条回采任务
        fallback = connection.execute(
            "SELECT shop_id FROM video_assets WHERE COALESCE(shop_id,'')<>'' LIMIT 1").fetchone()
        text_shop = str(fallback["shop_id"]) if fallback else "local"
    items = _guanghe_work_items(connection, video_ids)
    if not items:
        return {"rpa_id": "", "works": 0, "videos": 0}
    ids = sorted({item["work_id"] for item in items})
    payload = {"module": "content", "shop_id": text_shop, "ids": ids,
               "url": GUANGHE_WORKSPACE_URL}
    rpa_id = uuid4().hex
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'guanghe_work_status', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, text_shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    connection.commit()
    return {"rpa_id": rpa_id, "works": len(ids), "videos": len(items)}


def reset_target(connection, video_id, target, *, note=""):
    """运营核实「这条其实没发出去」后，把坑位退回可重试（2026-12-24）。

    为什么要有这个动作：状态是「待核对」（review = 页面填充完成、但发布没点成/没确认）时，
    自动重发可能造成重复发布，所以 RETRYABLE_TARGETS 里**没有** review，勾选框是禁用的；
    但一直卡着，运营也没法重试。运营去看一眼光合作品列表，确认确实没有这条，就点这里退回。

    退回时把 rpa_id 一起清掉：`_target_info` 是按执行回执重算状态的，不清就还是「待核对」。
    """
    from . import const

    ensure_tables(connection)
    target = str(target or "")
    if target not in TARGETS:
        raise ValueError("未知坑位")
    row = connection.execute(TARGET_ROWS + " WHERE t.video_id=? AND t.target=?",
                             (str(video_id), target)).fetchone()
    if row is None:
        raise ValueError("找不到这个坑位记录")
    info = _target_info(row)
    if info["status"] == "published":
        raise ValueError("这个坑位已确认发布，不能退回重试")
    asset = connection.execute("SELECT product_id, shop_id FROM video_assets WHERE video_id=?",
                               (str(video_id),)).fetchone()
    set_target(connection, str(video_id), target, "idle", rpa_id="",
               message=str(note or "运营已核实未发布，可重新发布")[:300], published_at="")
    db.log(connection, str((asset["shop_id"] if asset else "") or const.DEFAULT_SHOP),
           "local", "视频仓库 · 退回待核对坑位", "成功",
           detail=f"{video_id} / {TARGET_LABEL.get(target, target)}｜原状态：{info['status']}")
    return {"video_id": str(video_id), "target": target, "status": "idle",
            "previous": info["status"]}


def guanghe_sync_state(connection, rpa_id, video_ids=None):
    """查回采任务状态；完成时把结果写回 video_targets。返回进度字典。"""
    row = connection.execute(
        "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (str(rpa_id),)).fetchone()
    if row is None:
        return {"status": "missing", "message": "找不到这条回采任务"}
    state = str(row["status"] or "")
    if state not in ("done", "failed"):
        return {"status": state or "queued", "message": "执行端处理中"}
    try:
        data = json.loads(row["result"] or "{}")
    except ValueError:
        data = {}
    works = (data.get("facts") or {}).get("works") or []
    if state == "failed" or not works:
        return {"status": "failed",
                "message": str(data.get("message") or "没读到作品列表")[:160]}
    status_by_id = {str(work.get("id")): str(work.get("status") or "") for work in works}
    summary = {"published": 0, "failed": 0, "submitted": 0, "missing": 0}
    for item in _guanghe_work_items(connection, video_ids):
        text = status_by_id.get(item["work_id"])
        if text is None:
            summary["missing"] += 1
            continue
        if any(word in text for word in ("不通过", "未通过", "违规", "驳回")):
            new_status = "failed"
        elif any(word in text for word in ("已删除", "已下架")):
            new_status = "deleted"
        elif "通过" in text or "已发布" in text or "发布成功" in text:
            new_status = "published"
        else:
            new_status = "submitted"
        summary[new_status] += 1
        set_target(connection, item["video_id"], "guanghe", new_status, "",
                   f"回采：{text}（作品 {item['work_id']}）", work_id=item["work_id"])
    connection.commit()
    summary["status"] = "done"
    summary["message"] = "回采完成"
    return summary


GUANGHE_REJECTED_WORDS = ("审核不通过", "未通过", "作品违规", "驳回")


def guanghe_rejected_works(connection, video_ids=None):
    """已经回采确认「审核不通过/违规」且有作品 ID 的光合视频（删除对象）。"""
    ensure_tables(connection)
    rows = connection.execute(
        "SELECT t.video_id, t.work_id, t.message, t.updated_at, a.title, a.shop_id"
        " FROM video_targets t JOIN video_assets a ON a.video_id=t.video_id"
        " WHERE t.target='guanghe' AND COALESCE(t.work_id,'')<>''"
        " AND t.status IN ('failed','rejected')").fetchall()
    wanted = {str(item) for item in (video_ids or []) if str(item)}
    out = []
    for row in rows:
        if wanted and str(row["video_id"]) not in wanted:
            continue
        if not any(word in str(row["message"] or "") for word in GUANGHE_REJECTED_WORDS):
            continue
        out.append(row)
    return out


def guanghe_delete_rejected(connection, shop_id="", video_ids=None):
    """排队删除审核不通过的光合作品；只处理已回采确认不通过且有作品 ID 的行。"""
    rows = guanghe_rejected_works(connection, video_ids)
    if not rows:
        return {"rpa_id": "", "works": 0, "videos": 0,
                "message": "没有审核不通过且带回作品 ID 的光合视频需要删除"}
    active = connection.execute(
        "SELECT rpa_id FROM rpa_queue WHERE action='guanghe_work_delete'"
        " AND status IN ('queued','claimed') ORDER BY created_at DESC LIMIT 1").fetchone()
    if active is not None:
        return {"rpa_id": active["rpa_id"], "works": len({row["work_id"] for row in rows}),
                "videos": len(rows), "existing": True,
                "message": "已有删除任务在执行，继续等待原任务结果"}
    work_ids = list(dict.fromkeys(str(row["work_id"]) for row in rows))
    shop = str(shop_id or "").strip() or str(rows[0]["shop_id"] or "").strip() or "local"
    rpa_id = uuid4().hex
    payload = {"module": "content", "shop_id": shop, "ids": work_ids,
               "url": GUANGHE_WORKSPACE_URL, "mode": "delete_rejected"}
    connection.execute(
        "INSERT INTO rpa_queue VALUES (?, '', ?, 'guanghe_work_delete', ?, 'queued', NULL, '',"
        " '{}', ?, ?)",
        (rpa_id, shop, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    connection.commit()
    return {"rpa_id": rpa_id, "works": len(work_ids), "videos": len(rows),
            "message": f"已排队删除 {len(work_ids)} 个审核不通过的光合作品"}


def apply_guanghe_delete_results(connection, result):
    """把执行端「删除成功」的作品写回为 deleted；跳过/失败的保持原样。"""
    facts = (result or {}).get("facts") if isinstance((result or {}).get("facts"), dict) else {}
    results = facts.get("results") if isinstance(facts.get("results"), list) else []
    summary = {"deleted": 0, "missing": 0, "failed": 0, "skipped": 0}
    for item in results:
        if not isinstance(item, dict):
            continue
        work_id = str(item.get("id") or item.get("work_id") or "").strip()
        if item.get("ok") is True and work_id:
            for row in connection.execute(
                    "SELECT video_id FROM video_targets WHERE target='guanghe' AND work_id=?",
                    (work_id,)).fetchall():
                set_target(connection, row["video_id"], "guanghe", "deleted", "",
                           f"已删除审核不通过作品（作品 {work_id}）", work_id=work_id)
                summary["deleted"] += 1
        elif work_id and (item.get("missing") is True
                          or any(word in str(item.get("message") or "")
                                 for word in ("没找到作品", "找不到作品", "作品不存在"))):
            # 连续多次搜索都确认平台没有这个作品（旧任务没有 missing 字段，兼容按文字识别），
            # 标成 gone，别再把已经不在的作品长期堆在「审核不通过」里反复删。
            for row in connection.execute(
                    "SELECT video_id FROM video_targets WHERE target='guanghe' AND work_id=?",
                    (work_id,)).fetchall():
                set_target(connection, row["video_id"], "guanghe", "gone", "",
                           f"平台已搜不到该作品，标记为平台已无（作品 {work_id}）", work_id=work_id)
                summary["missing"] += 1
        elif item.get("skipped"):
            summary["skipped"] += 1
        else:
            summary["failed"] += 1
    return summary


def guanghe_delete_state(connection, rpa_id):
    """查删除任务进度；完成后把删除结果写回（重复调用幂等）。"""
    row = connection.execute(
        "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (str(rpa_id),)).fetchone()
    if row is None:
        return {"status": "missing", "message": "找不到这条删除任务"}
    state = str(row["status"] or "")
    if state not in ("done", "failed"):
        return {"status": state or "queued", "message": "执行端处理中"}
    try:
        data = json.loads(row["result"] or "{}")
    except ValueError:
        data = {}
    summary = apply_guanghe_delete_results(connection, data)
    connection.commit()
    summary["status"] = "done" if state == "done" and data.get("state") == "ok" else "failed"
    summary["message"] = str(data.get("message") or "删除任务已结束")
    return summary


# --------------------------------------------------------------- 文案被拦后的重写
def blocked_copy_paths(connection):
    """被「文案和商品不符」拦下的视频路径（视频仓库页面的提示用的是这个口径）。"""
    ensure_tables(connection)
    out = set()
    for row in connection.execute(
            "SELECT a.path AS path FROM video_assets a JOIN video_targets t ON t.video_id=a.video_id"
            " WHERE COALESCE(t.message,'') LIKE '%文案%'"):
        if str(row["path"] or "").strip():
            out.add(str(row["path"]))
    try:
        for row in connection.execute(
                "SELECT path FROM video_flywheel_files WHERE COALESCE(reason,'') LIKE '%文案%'"):
            if str(row["path"] or "").strip():
                out.add(str(row["path"]))
    except sqlite3.OperationalError:
        pass
    return out


def rewrite_blocked_copy(connection, shop_id="", paths=None, limit=300):
    """按商品标题重写「文案和商品不符」被拦下的视频文案。

    2026-12-24 用户反馈：视频仓库那一列写着「可以点『按商品标题重写文案』修正」，
    但按钮只在视频飞轮页（预览之后）才有 —— 这里补上视频仓库这条路的实现：
      · 给了 paths 就按这些；没给就把还在被拦的那些全重写；
      · 每条按「这个商品已经有几条视频」轮转 + 避开同商品已用过的标题（和导入时同一套）；
      · 重写完把被拦的坑位退回 idle，运营可以重新勾选发布。
    """
    from . import const, copy_guard

    ensure_tables(connection)
    wanted = [str(item) for item in (paths or []) if str(item or "").strip()]
    targets = wanted or sorted(blocked_copy_paths(connection))
    shop_default = str(shop_id or const.DEFAULT_SHOP)
    rewritten, skipped = [], []
    for path in targets[:int(limit)]:
        asset = connection.execute("SELECT * FROM video_assets WHERE path=?", (path,)).fetchone()
        if asset is None:
            skipped.append({"path": path, "reason": "视频不在仓库里"})
            continue
        product_id = str(asset["product_id"] or "")
        shop = str(asset["shop_id"] or "") or shop_default
        product_title = _product_title(connection, product_id, shop)
        if not product_title:
            skipped.append({"path": path, "reason": "商品没有标题，先用聚水潭/生意参谋补标题"})
            continue
        siblings = [str(row["video_id"]) for row in connection.execute(
            "SELECT video_id FROM video_assets WHERE product_id=? ORDER BY created_at, video_id",
            (product_id,))]
        ordinal = siblings.index(str(asset["video_id"])) if str(asset["video_id"]) in siblings else 0
        used = {str(row["title"] or "") for row in connection.execute(
            "SELECT title FROM video_assets WHERE product_id=? AND video_id<>?"
            " AND COALESCE(title,'')<>''", (product_id, asset["video_id"]))}
        picked = None
        for step in range(6):
            candidate = _auto_copy(connection, product_id, shop, ordinal + step,
                                   used_titles=used)
            title = str(candidate.get("title") or "")
            if not title:
                continue
            if copy_guard.problems(product_title, title, candidate.get("body") or "",
                                   candidate.get("topics") or []):
                used.add(title)
                continue
            picked = candidate
            break
        if picked is None:
            skipped.append({"path": path, "reason": "重写后仍过不了文案检查"})
            continue
        connection.execute(
            "UPDATE video_assets SET title=?, caption=?, topics=? WHERE video_id=?",
            (picked["title"][:60], str(picked.get("body") or "")[:1000],
             json.dumps(picked.get("topics") or [], ensure_ascii=False), asset["video_id"]))
        connection.execute(
            "UPDATE video_targets SET status='idle', message='', updated_at=?"
            " WHERE video_id=? AND COALESCE(message,'') LIKE '%文案%'",
            (db.now(), asset["video_id"]))
        try:
            connection.execute(
                "UPDATE video_flywheel_files SET reason=?, updated_at=? WHERE path=?",
                ("文案已按商品标题重写，重新发布即可", db.now(), path))
        except sqlite3.OperationalError:
            pass        # 飞轮表可能还没建（视频仓库单独用也能跑）
        rewritten.append({"path": path, "video_id": asset["video_id"],
                          "product_id": product_id, "title": picked["title"]})
    if rewritten:
        db.log(connection, shop_default, "local", "视频仓库 · 按商品标题重写文案", "完成",
               detail=f"重写 {len(rewritten)} 条｜跳过 {len(skipped)} 条")
    return {"rewritten": rewritten, "skipped": skipped, "count": len(rewritten)}
