"""全模块自检：哪些路真的跑通了、哪些只有一次演示、哪些没接。

判据分三层，不猜：
  1) **接口**：中台 HTTP 接口是否 200、返回是否像样；
  2) **实物**：数据库里有没有「做完的产物」（出图/素材/光合作品ID/搜推published…）；
  3) **最近一次**：`rpa_queue` 里这类动作最后一次成功是什么时候、成功/失败各多少。

用法：
    python tools/selfcheck.py            # 打印 + 写 data/_selfcheck.txt
    python tools/selfcheck.py --md       # 另外写 docs/自检-<日期>.md
"""

import io
import json
import sqlite3
import sys
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"
DB = ROOT / "data" / "jobs.sqlite3"


def http(path, timeout=12):
    url = BASE + path
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            try:
                return response.status, json.loads(body)
            except ValueError:
                return response.status, body
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")[:200]
    except Exception as error:  # noqa: BLE001
        return 0, str(error)[:200]


def db_rows(sql, args=()):
    with sqlite3.connect(DB) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(sql, args).fetchall()]


def db_one(sql, args=()):
    rows = db_rows(sql, args)
    return rows[0] if rows else {}


def action_stats(action):
    """某类 rpa 动作的状态分布 + 最近一次成功/失败时间。"""
    rows = db_rows("SELECT status, COUNT(*) AS n, MAX(updated_at) AS last FROM rpa_queue"
                   " WHERE action=? GROUP BY status", (action,))
    stats = {row["status"]: row["n"] for row in rows}
    ok = db_one("SELECT MAX(updated_at) AS t FROM rpa_queue WHERE action=? AND status='done'",
                (action,))
    bad = db_one("SELECT MAX(updated_at) AS t FROM rpa_queue WHERE action=? AND status='failed'",
                 (action,))
    return stats, (ok.get("t") or ""), (bad.get("t") or "")


def stamp(text):
    return str(text or "")[:16].replace("T", " ")


def hours_since(stamp_text):
    text = str(stamp_text or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    from datetime import timezone as _tz
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=_tz.utc)
    return (datetime.now(_tz.utc) - moment).total_seconds() / 3600


def rate_line(action, label):
    """一条链路的「成功率 + 最近成功多久以前」——专治「演示跑通过一次、真用就不行」。"""
    stats, ok_at, _bad_at = action_stats(action)
    if not stats:
        return "todo", "从没跑过（任务表里 0 条）"
    done = stats.get("done", 0)
    failed = stats.get("failed", 0)
    total = done + failed
    rate = (done / total) if total else 0.0
    age = hours_since(ok_at)
    age_text = "无成功记录" if age is None else (
        f"{age*60:.0f} 分钟前" if age < 1.5 else
        f"{age/24:.1f} 天前" if age >= 24 else f"{age:.0f} 小时前")
    detail = (f"成功{done}/失败{failed}"
              + (f"（成功率 {rate*100:.0f}%）" if total else "")
              + f"｜最近成功 {stamp(ok_at) or '无'}（{age_text}）")
    if done == 0:
        return "bad", detail
    if rate < 0.6:
        return "warn", detail + "｜失败率偏高，别当稳定链路"
    if age is not None and age > 48:
        return "warn", detail + "｜超 48 小时没复测，用前先单跑一篇"
    return "ok", detail


class Report:
    def __init__(self):
        self.lines = []
        self.problems = []

    def head(self, text):
        self.lines.append("")
        self.lines.append(f"== {text} ==")

    def row(self, name, level, detail):
        icon = {"ok": "✅", "warn": "⚠️", "bad": "❌", "todo": "🚧"}.get(level, "•")
        self.lines.append(f"{icon} {name}｜{detail}")
        if level in ("bad", "todo"):
            self.problems.append(f"{name}: {detail}")

    def text(self):
        return "\n".join(self.lines)


def main():
    report = Report()
    report.head("平台基础")
    code, health = http("/api/health")
    report.row("中台进程", "ok" if code == 200 else "bad", f"HTTP {code}")
    code, info = http("/api/rpa/info")
    rpa = (info or {}).get("rpa") or {}
    expected = (info or {}).get("expected_version") or ""
    online = bool(rpa.get("online"))
    same = rpa.get("version") == expected
    report.row("执行端在线", "ok" if online and same else "bad",
               f"online={online} 扩展={rpa.get('version') or '-'} 期望={expected}"
               + ("" if same else "｜版本不一致"))
    for name, path in (("模块总览", "/api/modules"), ("工作台概览", "/api/overview"),
                       ("看板数据", "/api/dashboard")):
        code, _ = http(path)
        report.row(name, "ok" if code == 200 else "bad", f"HTTP {code}")

    report.head("店铺 / 设置 / 通道")
    shops = db_rows("SELECT shop_id, label FROM shops")
    report.row("店铺", "ok" if shops else "bad", f"{len(shops)} 个：" +
               "、".join(row["shop_id"] for row in shops))
    settings = db_one("SELECT COUNT(*) AS n FROM settings")
    report.row("设置项", "ok" if settings.get("n") else "warn", f"{settings.get('n')} 条")
    mappings = db_one("SELECT COUNT(*) AS n FROM style_mappings")
    report.row("款号映射", "ok" if mappings.get("n") else "warn", f"{mappings.get('n')} 条")
    channels = db_rows("SELECT channel, state, reason FROM channel_states")
    opened = [row for row in channels if str(row.get("state") or "").lower() in ("open", "opened")]
    report.row("通道状态", "ok" if opened else "warn",
               f"{len(channels)} 条，OPEN {len(opened)} 条")
    import os
    keys = ("TAOBAO_APP_KEY", "TAOBAO_APP_SECRET", "TAOBAO_SESSION")
    missing = [key for key in keys if not os.getenv(key)]
    report.row("开放平台授权", "bad" if missing else "ok",
               "缺 " + "/".join(missing) if missing else "已配置（数据回流可用）")

    report.head("素材采集 / 商品")
    materials = db_one("SELECT COUNT(*) AS n FROM assets")
    report.row("素材库", "ok" if materials.get("n") else "warn", f"{materials.get('n')} 条记录")
    for action, label in (("collect_product", "采集商品素材（含主图/款号）"),
                          ("style_code_fetch", "补款号")):
        level, detail = rate_line(action, label)
        report.row(label, level, detail)

    report.head("商机发现 / 提报")
    code, insights = http("/api/insights")
    report.row("商机接口", "ok" if code == 200 else "bad", f"HTTP {code}")
    submissions = db_one("SELECT COUNT(*) AS n FROM submissions")
    report.row("提报记录", "ok" if submissions.get("n") else "warn", f"{submissions.get('n')} 条")
    for action in ("opportunity_probe", "opportunity_record", "opportunity_api_probe"):
        stats, ok_at, _ = action_stats(action)
        if stats:
            report.row(f"  {action}", "ok" if stats.get("done") else "warn",
                       f"成功{stats.get('done', 0)}/失败{stats.get('failed', 0)}"
                       f"｜最近 {stamp(ok_at) or '无'}")
    level, detail = rate_line("content_publish", "内容发布")
    report.row("内容发布（光合图文/视频）", level, detail)

    report.head("买家秀")
    runs = db_rows("SELECT run_id, status, created_at FROM buyershow_runs ORDER BY created_at DESC LIMIT 3")
    report.row("批次", "ok" if runs else "warn",
               "、".join(f"{row['run_id'][-8:]}({row['status']})" for row in runs) or "无")
    posts = db_one("SELECT COUNT(*) AS n FROM buyershow_posts")
    generated = db_one("SELECT COUNT(*) AS n FROM buyershow_posts WHERE status='generated'")
    report.row("篇/已出图", "ok" if generated.get("n") else "warn",
               f"{posts.get('n')} 篇，已出图 {generated.get('n')} 篇")
    archived = db_one("SELECT COUNT(*) AS n FROM buyershow_posts WHERE archive_dir IS NOT NULL"
                      " AND archive_dir != ''")
    report.row("共享盘归档", "ok" if archived.get("n") else "warn", f"{archived.get('n')} 篇有 📁")
    guanghe = db_one("SELECT COUNT(*) AS n FROM buyershow_posts WHERE guanghe_work_id IS NOT NULL"
                     " AND guanghe_work_id != ''")
    report.row("光合已发/有作品 ID", "ok" if guanghe.get("n") else "warn", f"{guanghe.get('n')} 篇")
    videos = db_one("SELECT COUNT(*) AS n FROM buyershow_posts WHERE video_key IS NOT NULL"
                    " AND video_key != ''")
    report.row("成片", "ok" if videos.get("n") else "warn", f"{videos.get('n')} 条")
    for action, label in (("buyershow_space_upload", "图片空间上传（买家秀）"),
                          ("guanghe_work_status", "光合作品状态回采")):
        level, detail = rate_line(action, label)
        report.row(label, level, detail)

    report.head("搜推素材")
    for action, label in (("soutui_image", "发图文"), ("soutui_video", "发视频"),
                          ("soutui_slots", "坑位探测")):
        level, detail = rate_line(action, label)
        report.row(label, level, detail)
    state = db_rows("SELECT soutui_status, COUNT(*) AS n FROM buyershow_posts"
                    " WHERE soutui_status IS NOT NULL AND soutui_status != '' GROUP BY 1")
    report.row("篇级状态", "ok" if state else "warn",
               "、".join(f"{row['soutui_status']}={row['n']}" for row in state) or "无")
    reuse = db_one("SELECT COUNT(*) AS n FROM rpa_queue WHERE action='soutui_image'"
                   " AND result LIKE '%图片空间预查%'")
    report.row("图片空间预查（零上传复用）", "ok" if reuse.get("n") else "warn",
               f"{reuse.get('n')} 条回执带预查记录")
    real_api = db_one("SELECT COUNT(*) AS n FROM rpa_queue WHERE action='soutui_api_publish'"
                      " AND status='done' AND json_extract(payload,'$.confirm')=1")
    api_stats, _, _ = action_stats("soutui_api_publish")
    report.row("协议发布（写）", "bad" if not real_api.get("n") else "ok",
               f"真发成功 {real_api.get('n')}／自检+失败 {api_stats.get('done', 0) - real_api.get('n')}"
               f"+{api_stats.get('failed', 0)}｜平台一律回 system_busy，这条路没打通（读接口是通的）")

    report.head("视频仓库")
    code, payload = http("/api/videos?limit=5")
    count = len((payload or {}).get("videos") or []) if isinstance(payload, dict) else 0
    report.row("视频仓库接口", "ok" if code == 200 else "bad", f"HTTP {code}，返回 {count} 条")
    for action, label in (("attach_basic_video", "千牛主图视频位"),
                          ("gemini_video", "Gemini 生视频")):
        level, detail = rate_line(action, label)
        report.row(f"  {label}", level, detail)

    report.head("数据回流 / 其它")
    metrics = db_one("SELECT COUNT(*) AS n FROM metrics_daily")
    report.row("metrics_daily", "bad" if not metrics.get("n") else "ok",
               f"{metrics.get('n')} 行" + ("（等开放平台授权，见 tools/open_check.py）"
                                           if not metrics.get("n") else ""))
    try:
        from contentops import const
        auto = const.POSITION_TARGET.get("subscription", {})
        report.row("关注/订阅频道", "todo",
                   f"执行端未接（auto={auto.get('auto') if isinstance(auto, dict) else auto}）")
    except Exception as error:  # noqa: BLE001
        report.row("关注/订阅频道", "todo", f"读 const 失败：{error}")

    text = report.text()
    (ROOT / "data" / "_selfcheck.txt").write_text(text, encoding="utf-8")
    print(text)
    print()
    print(f"汇总：{len(report.problems)} 个未跑通/未接")
    for item in report.problems:
        print("  -", item)
    # 用之前必须单跑一篇验证的链路（成功率低 / 超 48 小时没复测）
    risky = []
    for action, label in (("attach_basic_video", "千牛主图视频位"),
                          ("buyershow_space_upload", "图片空间上传（买家秀）"),
                          ("soutui_video", "搜推发视频"),
                          ("content_publish", "光合发布"),
                          ("soutui_image", "搜推发图文")):
        level, detail = rate_line(action, label)
        if level != "ok":
            risky.append(f"{label}：{detail}")
    if risky:
        print()
        print("⚠️ 用之前先单跑一篇验证（别按「以前跑通过」直接用）：")
        for item in risky:
            print("  -", item)
    if "--md" in sys.argv:
        path = ROOT / "docs" / f"自检-{datetime.now().strftime('%Y-%m-%d')}.md"
        extra = ""
        if risky:
            extra = "\n\n## 用之前先单跑一篇验证\n\n" + "\n".join(f"- {item}" for item in risky) + "\n"
        path.write_text("# 全模块自检（" + datetime.now().strftime("%Y-%m-%d %H:%M") + "）\n\n"
                        "判据：接口 200 + 数据库里有产物 + 该类动作的成功率与「最近成功多久以前」。\n\n```\n"
                        + text + "\n```\n" + extra, encoding="utf-8")
        print("markdown 写到", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
