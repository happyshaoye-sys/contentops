# -*- coding: utf-8 -*-
"""主图视频「真实上传」验证：给一个视频位为空的商品，导入成片 → 只发主图视频位 → 拍回执。

用法：
    python tools/verify_video_publish.py <商品ID>                # 自动找该商品已有成片
    python tools/verify_video_publish.py <商品ID> --video 路径    # 指定成片
    python tools/verify_video_publish.py <商品ID> --inspect-only  # 先只查不挂

设计原则：
  * 只用同一商品的成片，绝不把别的商品的视频塞进来；
  * 找不到成片就报错退出，不猜；
  * 回执原样打印 message + facts 关键字段，方便判断是否真的走到「确认上传」。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "jobs.sqlite3"
API = "http://127.0.0.1:18765"
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")


def api(path: str, payload=None):
    key = (ROOT / "data" / "api.key").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(
        API + path,
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Contentops-Key": key},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:  # noqa: UP035
        body = error.read().decode("utf-8", "replace")
        raise SystemExit(f"[接口报错 {error.code}] {body}") from None


def find_existing_video(product_id: str) -> Path | None:
    """在该商品自己的成片里找一条还在硬盘上的（优先视频仓库登记的）。"""
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT path FROM video_assets WHERE product_id=? ORDER BY created_at DESC",
        (product_id,),
    ).fetchall()
    conn.close()
    for (raw,) in rows:
        local = str(raw).split(":", 1)[1] if str(raw).startswith("local:") else str(raw)
        candidate = Path(local)
        if not candidate.is_absolute():
            candidate = (ROOT / local).resolve()
        if candidate.suffix.lower() in VIDEO_EXT and candidate.is_file():
            return candidate
    return None


def guess_share_dir(product_id: str) -> Path | None:
    """兜底：在 data 目录附近找 <商品ID>-*.mp4（共享盘同步下来的成片）。"""
    patterns = [
        str(ROOT / "data" / "**" / f"{product_id}-*"),
        str(ROOT / "**" / f"{product_id}-*"),
    ]
    for pattern in patterns:
        hits = [Path(p) for p in glob.glob(pattern, recursive=True)
                if Path(p).suffix.lower() in VIDEO_EXT and Path(p).is_file()]
        if hits:
            hits.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return hits[0]
    return None


def wait_receipt(rpa_id: str, seconds: int = 600):
    deadline = time.time() + seconds
    while time.time() < deadline:
        conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)
        ).fetchone()
        conn.close()
        if row and row[0] in ("done", "failed", "cancelled"):
            try:
                payload = json.loads(row[1] or "{}")
            except Exception:  # noqa: BLE001
                payload = {}
            return row[0], payload
        time.sleep(3)
    return "timeout", {}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("product_id")
    parser.add_argument("--video", default="")
    parser.add_argument("--inspect-only", action="store_true")
    parser.add_argument("--probe-card", action="store_true",
                        help="真流程跑一遍但跳过上传（skip_upload），只看素材中心有没有卡片/视频位是否为空")
    args = parser.parse_args()
    product_id = args.product_id.strip()
    if not product_id.isdigit():
        raise SystemExit("商品 ID 必须是纯数字")

    if args.video:
        video = Path(args.video)
        if not video.is_file():
            raise SystemExit(f"视频不存在：{video}")
        stem = video.stem
        if product_id not in stem:
            print(f"[注意] 文件名 {video.name} 里没有商品 ID {product_id}，确认是你想要的成片再继续")
    else:
        video = find_existing_video(product_id) or guess_share_dir(product_id)
    if args.probe_card and not video:
        video = Path(os.environ.get("TEMP", ".")) / "vidtest" / "979734579639-import-test.mp4"
    if not video or not video.is_file():
        raise SystemExit(f"商品 {product_id} 没有可用成片：先用视频成片任务生成，或用 --video 指定")
    print(f"成片：{video}（{video.stat().st_size / 1024:.0f} KB）")

    if args.probe_card:
        res = api("/api/content/attach-video", {
            "product_id": product_id, "video_path": str(video),
            "skip_upload": True, "video_name": "__probe_no_such_video__"})
        print(f"探卡 rpa：{res.get('rpa_id')}（skip_upload=1，不会真的传文件）")
        status, payload = wait_receipt(res["rpa_id"])
        print(f"状态：{status}｜{payload.get('message', '')}")
        facts = payload.get("facts") or {}
        for key in ("already_attached", "search_word", "slot_open", "cards"):
            if key in facts:
                print(f"   {key}={json.dumps(facts[key], ensure_ascii=False)[:200]}")
        return


    if args.inspect_only:
        res = api("/api/content/attach-video",
                  {"product_id": product_id, "video_path": str(video), "inspect_only": True})
        print(f"只查不挂 rpa：{res.get('rpa_id')}")
        status, payload = wait_receipt(res["rpa_id"])
        print(f"状态：{status}｜{payload.get('message', '')}")
        print(f"坑位已占用：{(payload.get('facts') or {}).get('already_attached')}")
        return

    imported = api("/api/videos/local/import",
                   {"items": [{"path": str(video), "product_id": product_id}]})
    entries = (imported.get("imported") or [])
    for skipped in imported.get("skipped") or []:
        print(f"[跳过] {skipped.get('path')}｜{skipped.get('reason')}")
    if not entries:
        raise SystemExit("导入没成功，先修导入再说")
    entry = entries[0]
    print(f"导入：video_id={entry['video_id']}｜商品 {entry['product_id']}｜标题 {entry['title']}")

    queued = api("/api/videos/publish", {"video_id": entry["video_id"], "targets": ["main"]})
    rpa_ids = [item.get("rpa_id") for item in queued.get("queued") or [] if item.get("rpa_id")]
    for skipped in queued.get("skipped") or []:
        print(f"[未排队] {skipped}")
    if not rpa_ids:
        raise SystemExit(f"没排上队：{queued}")
    print(f"已排队 {len(rpa_ids)} 条，等回执…")
    for rpa_id in rpa_ids:
        status, payload = wait_receipt(rpa_id)
        facts = payload.get("facts") or {}
        print(f"—— rpa {rpa_id}")
        print(f"   状态：{status}")
        print(f"   回执：{payload.get('message', '')}")
        print(f"   already_attached={facts.get('already_attached')}")
        for key in ("uploaded", "video_name", "confirm_text", "steps"):
            if key in facts:
                print(f"   {key}={json.dumps(facts[key], ensure_ascii=False)[:300]}")
        hint = payload.get("message") or ""
        if "确认上传" in hint or facts.get("already_attached") is False:
            print("   >>> 走到上传流程了，重点看页面上视频位是否真的多了一条")
        elif "已经有视频" in hint:
            print("   >>> 这个商品视频位其实不空，换一个商品")


if __name__ == "__main__":
    main()
