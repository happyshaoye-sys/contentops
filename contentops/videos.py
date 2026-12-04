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
from pathlib import Path
from uuid import uuid4

from . import db

TARGETS = ("main", "soutui", "guanghe")
TARGET_LABEL = {"main": "主图视频位", "soutui": "搜推素材位", "guanghe": "光合视频"}
TARGET_SUPPORTED = {"main": True, "soutui": True, "guanghe": True}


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
            message TEXT DEFAULT '', updated_at TEXT,
            PRIMARY KEY (video_id, target)
        );
        CREATE INDEX IF NOT EXISTS idx_video_assets_product ON video_assets (product_id);
    """)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(video_assets)")}
    if "poster" not in columns:
        connection.execute("ALTER TABLE video_assets ADD COLUMN poster TEXT DEFAULT ''")


def register(connection, *, path, run_id="", product_id="", idx=0, archive_dir="",
             source="jimeng", prompt="", note="", video_id="", poster=""):
    """登记一条视频（同一 path 只登记一次）。返回 video_id。"""
    ensure_tables(connection)
    text = str(path or "")
    existing = connection.execute(
        "SELECT video_id FROM video_assets WHERE path=?", (text,)).fetchone()
    if existing:
        if poster:
            connection.execute("UPDATE video_assets SET poster=? WHERE video_id=? AND poster=''",
                               (str(poster), str(existing["video_id"])))
        return str(existing["video_id"])
    vid = video_id or f"vid-{uuid4().hex[:12]}"
    connection.execute(
        "INSERT INTO video_assets (video_id, run_id, product_id, idx, path, archive_dir,"
        " source, prompt, note, poster, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (vid, str(run_id or ""), str(product_id or ""), int(idx or 0), text,
         str(archive_dir or ""), str(source or "jimeng"), str(prompt or "")[:500],
         str(note or "")[:200], str(poster or ""), db.now()))
    for target in TARGETS:
        connection.execute(
            "INSERT OR IGNORE INTO video_targets (video_id, target, status, rpa_id, message,"
            " updated_at) VALUES (?, ?, 'idle', '', '', ?)", (vid, target, db.now()))
    return vid


def set_target(connection, video_id, target, status, rpa_id="", message=""):
    ensure_tables(connection)
    connection.execute(
        "INSERT INTO video_targets (video_id, target, status, rpa_id, message, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(video_id, target) DO UPDATE SET"
        " status=excluded.status, rpa_id=excluded.rpa_id, message=excluded.message,"
        " updated_at=excluded.updated_at",
        (video_id, target, status, rpa_id or "", str(message or "")[:300], db.now()))


def list_videos(connection, limit=200):
    ensure_tables(connection)
    rows = connection.execute(
        "SELECT * FROM video_assets ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
    targets = {}
    for row in connection.execute("SELECT * FROM video_targets"):
        targets.setdefault(row["video_id"], {})[row["target"]] = {
            "status": row["status"], "rpa_id": row["rpa_id"], "message": row["message"],
            "updated_at": row["updated_at"], "supported": TARGET_SUPPORTED.get(row["target"], False),
            "label": TARGET_LABEL.get(row["target"], row["target"]),
        }
    out = []
    root = Path(db.DATA).resolve().parent
    for row in rows:
        item = dict(row)
        path = str(item.get("path") or "")
        local = path.split(":", 1)[1] if path.startswith("local:") else path
        full = (root / local).resolve() if local else None
        item["exists"] = bool(full and full.is_file())
        item["size_kb"] = int(full.stat().st_size / 1024) if item["exists"] else 0
        item["url"] = f"/api/buyershow/image?key={path}" if path.startswith("local:") else ""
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
            "label": TARGET_LABEL[target], "rpa_id": "", "message": ""})
            for target in TARGETS}
        out.append(item)
    return out


def sync_from_posts(connection):
    """把 buyershow_posts 里已生成的视频补登记进仓库（幂等）。"""
    ensure_tables(connection)
    added = 0
    rows = connection.execute(
        "SELECT run_id, product_id, idx, video_key, video_archive_dir, video_prompt, video_status"
        " FROM buyershow_posts WHERE video_key<>''").fetchall()
    for row in rows:
        before = connection.total_changes
        register(connection, path=row["video_key"], run_id=row["run_id"],
                 product_id=row["product_id"], idx=int(row["idx"] or 0),
                 archive_dir=row["video_archive_dir"] or "",
                 prompt=row["video_prompt"] or "", note="来自买家秀")
        if connection.total_changes > before:
            added += 1
    return added


def publish(connection, video_id, targets, link_product_id="", dry_run=False):
    """按勾选的坑位发布；返回 {queued: [...], skipped: [...]}。"""
    from . import engine

    ensure_tables(connection)
    row = connection.execute("SELECT * FROM video_assets WHERE video_id=?", (video_id,)).fetchone()
    if row is None:
        raise ValueError("视频不存在")
    asset = dict(row)
    if not asset.get("run_id") or not asset.get("product_id"):
        raise ValueError("这条视频没有关联批次，不能自动发布")
    queued, skipped = [], []
    for target in targets:
        target = str(target or "").strip()
        if target not in TARGETS:
            skipped.append({"target": target, "reason": "未知坑位"})
            continue
        if not TARGET_SUPPORTED.get(target):
            set_target(connection, video_id, target, "unsupported",
                       message="执行端未接入，需人工上传")
            skipped.append({"target": target, "reason": "执行端未接入"})
            continue
        if target == "guanghe":
            rpa_id, error = engine.enqueue_buyershow_guanghe_video(
                connection, asset["run_id"], asset["product_id"], int(asset["idx"]),
                dry_run=dry_run, link_product_id=link_product_id)
        elif target == "soutui":
            rpa_id, error = engine.enqueue_soutui_video_post(
                connection, asset["run_id"], asset["product_id"], int(asset["idx"]),
                dry_run=dry_run)
        else:
            rpa_id, error = engine.enqueue_buyershow_main_video(
                connection, asset["run_id"], asset["product_id"], int(asset["idx"]))
        if not rpa_id:
            set_target(connection, video_id, target, "failed", message=str(error or "排队失败"))
            skipped.append({"target": target, "reason": str(error or "排队失败")})
            continue
        set_target(connection, video_id, target, "queued", rpa_id=rpa_id, message="已排队")
        queued.append({"target": target, "rpa_id": rpa_id})
    return {"queued": queued, "skipped": skipped}
