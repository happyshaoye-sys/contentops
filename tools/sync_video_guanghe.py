# -*- coding: utf-8 -*-
"""回采「光合视频」的真实发布状态并写回 video_targets（手动跑）。

背景（2026-12-09）：
    视频仓库里「光合视频」一直停在「已提交」：
      · 执行回执只有 facts.submitted=true（点了发布按钮），没有成功证据
      · 但回执里**带作品 ID**（facts.work_id），实测 10/10 都有
    所以可以复用买家秀那套 guanghe_work_status 动作，按作品 ID 查真实状态。

只处理 target='guanghe'（按需求：只回采光合）。

状态映射（与买家秀图文一致）：
    含「不通过」      → video_targets.status = 'failed'
    含「通过」或「已发布」→ 'published'
    其它（审核中/加载中）→ 保持 'submitted'，只更新 message

用法：
    python tools/sync_video_guanghe.py              # 回采最近 60 条没确认的光合视频
    python tools/sync_video_guanghe.py --limit 200
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine, videos  # noqa: E402

SHOP = "basichouse_jituan"
WORKSPACE_URL = "https://creator.guanghe.taobao.com/page/workspace/tb"


def classify(status_text: str) -> str:
    """把平台状态词映射成 video_targets.status。"""
    text = str(status_text or "")
    if "不通过" in text:
        return "failed"
    if "通过" in text or "已发布" in text:
        return "published"
    return "submitted"


def main() -> int:
    parser = argparse.ArgumentParser(description="回采光合视频发布状态")
    parser.add_argument("--limit", type=int, default=60)
    args = parser.parse_args()

    with db.connect() as connection:
        videos.ensure_tables(connection)
        rows = connection.execute(
            "SELECT t.video_id, t.status, t.rpa_id, q.result FROM video_targets t"
            " LEFT JOIN rpa_queue q ON q.rpa_id=t.rpa_id"
            " WHERE t.target='guanghe' AND COALESCE(t.status,'')<>'published'"
            " ORDER BY t.updated_at DESC LIMIT ?", (args.limit,)).fetchall()
        prepared = []
        for row in rows:
            try:
                receipt = json.loads(row["result"] or "{}")
            except ValueError:
                continue
            facts = receipt.get("facts") if isinstance(receipt.get("facts"), dict) else {}
            work_id = str(facts.get("work_id") or "")
            if work_id:
                prepared.append({"video_id": row["video_id"], "work_id": work_id})

    if not prepared:
        print("没有可回采的光合视频（要么没有作品 ID，要么都已经确认过）")
        return 0

    ids = sorted({item["work_id"] for item in prepared})
    print(f"准备回采 {len(ids)} 个作品（覆盖 {len(prepared)} 条视频）")

    payload = {"module": "content", "shop_id": SHOP, "ids": ids, "url": WORKSPACE_URL}
    rpa_id = uuid4().hex
    with db.connect() as connection:
        connection.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'guanghe_work_status', ?, 'queued', NULL, '',"
            " '{}', ?, ?)",
            (rpa_id, SHOP, json.dumps(payload, ensure_ascii=False), db.now(), db.now()))
    engine.wake()

    works = []
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(6)
        with db.connect() as connection:
            row = connection.execute(
                "SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        if row["status"] in ("done", "failed"):
            data = json.loads(row["result"] or "{}")
            works = (data.get("facts") or {}).get("works") or []
            print("执行端状态:", row["status"], "|", str(data.get("message"))[:120])
            break

    if not works:
        print("没读到作品列表，数据库不动（稍后重跑即可）")
        return 0

    status_by_id = {str(work.get("id")): str(work.get("status") or "") for work in works}
    with db.connect() as connection:
        published = failed = submitted = missing = 0
        for item in prepared:
            text = status_by_id.get(item["work_id"])
            if text is None:
                missing += 1
                continue
            new_status = classify(text)
            if new_status == "published":
                published += 1
            elif new_status == "failed":
                failed += 1
            else:
                submitted += 1
            videos.set_target(connection, item["video_id"], "guanghe", new_status, "",
                              f"回采：{text}（作品 {item['work_id']}）")
        connection.commit()
        print(f"\n已发布 {published}｜失败 {failed}｜仍在审核 {submitted}｜未采到 {missing}")
        stats = connection.execute(
            "SELECT COALESCE(NULLIF(status,''),'(空)') AS s, COUNT(*) AS n FROM video_targets"
            " WHERE target='guanghe' GROUP BY s ORDER BY n DESC").fetchall()
        print("光合视频状态分布：", {row["s"]: row["n"] for row in stats})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
