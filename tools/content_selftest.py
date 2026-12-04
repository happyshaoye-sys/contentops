"""内容中心自检：发布页取证 → 光合填充（dry-run，不提交）→ 逐字段回读。

用法：
  python tools/content_selftest.py probe          # 只做发布页取证
  python tools/content_selftest.py fill           # 生成文案 + 自检填充（不提交）
  python tools/content_selftest.py fill <task_id> # 指定任务
"""

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
SHOP = "basichouse_jituan"
problems = []


def call(path, method="GET", body=None, timeout=90):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def check(ok, name, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' · ' + str(extra)) if extra else ''}")
    if not ok:
        problems.append(name)


def wait_job(rpa_id, action, seconds=150):
    conn = sqlite3.connect(r"data/jobs.sqlite3")
    conn.row_factory = sqlite3.Row
    deadline = time.time() + seconds
    while time.time() < deadline:
        time.sleep(2)
        row = conn.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        if row and row["status"] in ("done", "failed"):
            conn.close()
            try:
                return row["status"], json.loads(row["result"] or "{}")
            except (TypeError, ValueError):
                return row["status"], {}
        print("   …等待中", end="\r")
    conn.close()
    return "timeout", {}


def latest_content_task():
    conn = sqlite3.connect(r"data/jobs.sqlite3")
    row = conn.execute("SELECT id FROM tasks WHERE module='content' ORDER BY created_at DESC LIMIT 1").fetchone()
    conn.close()
    return row[0] if row else ""


def do_probe(extra=None):
    body = {"shop": SHOP}
    body.update(extra or {})
    status, created = call("/api/content/probe", "POST", body)
    check(status == 200, "排队发布页取证", created.get("message") or created.get("error"))
    if status != 200:
        return
    state, result = wait_job(created["probe_id"], "content_probe")
    check(state == "done", "取证任务完成", state)
    facts = (result.get("facts") or {})
    print("  页面：", facts.get("url"))
    print("  输入控件：", len(facts.get("inputs") or []), "｜文件上传：", len(facts.get("fileInputs") or []),
          "｜按钮：", len(facts.get("buttons") or []))
    hits = [row["keyword"] for row in (facts.get("sections") or []) if row.get("found")]
    print("  命中区块：", "、".join(hits) or "无")
    for row in (facts.get("inputs") or [])[:12]:
        print(f"    {row['tag']}{'/' + row['type'] if row['type'] else ''} "
              f"ph={row['placeholder'][:20]!r} cls={row['className'][:32]!r} vis={row['visible']}")
    for row in (facts.get("radios") or [])[:8]:
        print(f"    radio {row['label'][:24]!r} checked={row['checked']}")
    print("  正文容器：", str(facts.get("richTextOuter"))[:600])
    print("  工具条：", json.dumps(facts.get("toolbarTexts") or [], ensure_ascii=False)[:300])
    if facts.get("click_after"):
        after = facts["click_after"]
        print("  点击", after.get("clicked"), "后：", str((after.get("state") or {}).get("bodySample"))[:400])
        print("    弹层控件：", json.dumps((after.get("state") or {}).get("inputs") or [], ensure_ascii=False)[:500])


def do_fill(task_id, image_path=""):
    if not task_id:
        print("没有内容中心任务")
        problems.append("no-task")
        return
    status, generated = call(f"/api/tasks/{task_id}/copy", "POST", {"form": "image"})
    check(status == 200, "生成文案", generated.get("problems") or "ok")
    body = {"dry_run": True}
    if image_path:
        body["image_path"] = image_path
    status, created = call(f"/api/tasks/{task_id}/content-publish", "POST", body)
    check(status == 200, "排队光合自检填充", created.get("message") or created.get("error"))
    if status != 200:
        return
    state, result = wait_job(created["probe_id"], "content_publish", 180)
    check(state in ("done", "failed"), "填充任务结束", state)
    facts = result.get("facts") or {}
    print("  回执：", str(result.get("message"))[:200])
    for step in facts.get("steps") or []:
        check(step.get("ok"), f"字段 {step.get('name')}", step.get("detail"))
    if not (facts.get("steps") or []):
        print("  没有逐字段结果，页面样本：", str(facts.get("bodySample"))[:200])


def do_debug(image_path=""):
    body = {"shop": SHOP, "debug_entry": True}
    if image_path:
        body["image_path"] = image_path
    status, created = call("/api/content/probe", "POST", body)
    check(status == 200, "排队入口调试", created.get("message") or created.get("error"))
    if status != 200:
        return
    state, result = wait_job(created["probe_id"], "content_probe", 120)
    check(state in ("done", "failed"), "调试任务结束", state)
    facts = result.get("facts") or {}
    print("  回执：", str(result.get("message"))[:400])
    print("  入口：", json.dumps(facts.get("entry") or {}, ensure_ascii=False))
    detail = facts.get("detail") or {}
    for step, row in enumerate(detail.get("chain") or []):
        print(f"  链{step}: {row['tag']}.{row['cls']} href={row['href'] or '-'}")
        print(f"        {row['outer'][:180]}")
    for row in detail.get("files") or []:
        print(f"  file: accept={row['accept']!r} multiple={row['multiple']} cls={row['cls']!r}")
        print(f"        {row['outer']}")
    print("  事件：", json.dumps(facts.get("events") or [], ensure_ascii=False)[:1200])
    print("  网络：", json.dumps(facts.get("nets") or [], ensure_ascii=False)[:600])
    print("  截图：", json.dumps(facts.get("shots") or {}, ensure_ascii=False))
    print("  页面埋点：", json.dumps(facts.get("hooks") or {}, ensure_ascii=False)[:400])
    print("  候选路由：", json.dumps(facts.get("mined") or {}, ensure_ascii=False)[:1200])
    print("  塞文件：", json.dumps(facts.get("upload") or {}, ensure_ascii=False))
    print("  点击前：", json.dumps(facts.get("before") or {}, ensure_ascii=False)[:300])
    print("  点击后：", json.dumps(facts.get("after") or {}, ensure_ascii=False)[:300])


mode = sys.argv[1] if len(sys.argv) > 1 else "fill"
task_id = sys.argv[2] if len(sys.argv) > 2 else latest_content_task()
if mode == "probe":
    do_probe()
elif mode == "pclick":
    do_probe({"probe_click": sys.argv[2]}) if len(sys.argv) > 2 else do_probe()
elif mode == "debug":
    do_debug(sys.argv[2] if len(sys.argv) > 2 else "")
else:
    print("任务：", task_id)
    do_fill(task_id, sys.argv[3] if len(sys.argv) > 3 else "")

print()
print("全部通过" if not problems else f"有 {len(problems)} 项不通过：{' / '.join(problems)}")
