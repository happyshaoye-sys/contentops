"""文案字数回测：两渠道的标题 / 去话题正文 / 光合含话题正文，看真实分布再定软目标。

只读。任务书 §4：报告样本数、P25、中位数、P75 和实际表单上限；来源不明的稿件单列。

用法：
    python tools/copy_length_backtest.py            # 近 90 天
    python tools/copy_length_backtest.py 30
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db  # noqa: E402

TAG_RE = re.compile(r"#[^#\s，。,.!！?？；;]{1,16}")

# 两处表单上限（从发布 payload 的截断处取，见 engine.enqueue_soutui_image / enqueue_buyershow_guanghe）
FORM_LIMITS = {"soutui_title": 20, "soutui_body": 1000, "guanghe_title": 30, "guanghe_body": 1000}


def percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    position = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return ordered[position]


def summary(label: str, values: list[int]) -> str:
    if not values:
        return f"  {label}: 无样本"
    return (f"  {label}: n={len(values)} 最小 {min(values)} P25 {percentile(values, .25)} "
            f"中位 {percentile(values, .5)} P75 {percentile(values, .75)} 最大 {max(values)}")


def strip_topics(text: str) -> str:
    return re.sub(r"\s{2,}", " ", TAG_RE.sub(" ", str(text or ""))).strip()


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 90
    connection = sqlite3.connect(f"file:{db.DB_PATH}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT p.title, p.body, p.publish, p.publish = '' AS no_publish, r.provider, r.publish_mode,"
        " json_valid(p.topics) AS topics_ok, p.topics"
        " FROM buyershow_posts p JOIN buyershow_runs r ON r.run_id=p.run_id"
        " WHERE r.created_at >= datetime('now', ?) AND COALESCE(p.title,'') <> ''",
        (f"-{days} days",)).fetchall()
    connection.close()

    known, unknown = [], []
    for row in rows:
        topics = []
        if row["topics_ok"]:
            try:
                topics = [str(tag) for tag in json.loads(row["topics"] or "[]")]
            except ValueError:
                topics = []
        body = str(row["body"] or "").strip()
        if not body or not topics:
            unknown.append(row)        # 缺正文或缺话题：来源不完整，单列
            continue
        known.append({
            "title": str(row["title"] or ""),
            "plain_body": strip_topics(body),
            "with_topics": body if TAG_RE.search(body) else f"{body} {' '.join(topics)}".strip(),
            "publish": str(row["publish"] or ""),
        })

    print(f"样本窗口：近 {days} 天｜有效样本 {len(known)} 条｜来源不完整（缺正文/话题）{len(unknown)} 条")
    print("表单上限（发布 payload 的实际截断）：", FORM_LIMITS)
    title = [len(item["title"]) for item in known]
    plain = [len(item["plain_body"]) for item in known]
    with_tags = [len(item["with_topics"]) for item in known]
    print(summary("标题字数", title))
    print(summary("去话题正文字数", plain))
    print(summary("光合含话题正文字数", with_tags))
    over_title = sum(1 for value in title if value > FORM_LIMITS["soutui_title"])
    print(f"  标题超过搜推 20 字上限：{over_title} 条（占 {over_title * 100 / max(1, len(title)):.1f}%）")
    over_body = sum(1 for value in plain if value > FORM_LIMITS["soutui_body"])
    print(f"  正文超过 1000 字上限：{over_body} 条")
    tag_counts = [len(TAG_RE.findall(item["with_topics"])) for item in known]
    if tag_counts:
        print(summary("每条话题数", tag_counts))
    print("\n说明：这些样本是已经落库、准备发两渠道的买家秀稿件；渠道差异（搜推不带话题、光合带话题）"
          "是 2026-12-18 §4 起才写进 payload 的，所以这份回测反映的是**入库文案**的分布，"
          "不是平台上真实发布后的回执字数。")


if __name__ == "__main__":
    main()
