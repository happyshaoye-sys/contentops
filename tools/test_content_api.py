"""联调：给内容中心任务生成文案（标题/正文/话题/关联商品），并验证保存与校验。

用法：D:\\python\\python.exe tools/test_content_api.py [task_id]
不带参数时自动挑一个 content 模块的任务；没有就打印提示。
"""

import json
import sqlite3
import sys
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
problems = []


def call(path, method="GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def check(ok, name, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' · ' + str(extra)) if extra else ''}")
    if not ok:
        problems.append(name)


task_id = sys.argv[1] if len(sys.argv) > 1 else ""
if not task_id:
    conn = sqlite3.connect(r"data/jobs.sqlite3")
    row = conn.execute("SELECT id FROM tasks WHERE module='content' ORDER BY created_at DESC LIMIT 1").fetchone()
    conn.close()
    task_id = row[0] if row else ""
if not task_id:
    print("没有 content 模块的任务：先在界面里用「内容中心 · 逛逛」建一条任务再跑")
    raise SystemExit(1)
print("任务：", task_id)

for form in ("image", "video"):
    status, result = call(f"/api/tasks/{task_id}/copy", "POST", {"form": form})
    check(status == 200, f"[{form}] 生成接口返回 200", status)
    if status != 200:
        print("  ", result)
        continue
    print(f"  标题：{result.get('title')}（{len(result.get('title') or '')} 字）")
    print(f"  话题：{result.get('tags')}")
    print(f"  正文首句：{(result.get('caption') or '').splitlines()[0]}")
    print(f"  正文长度：{len(result.get('caption') or '')} 字 · 关联商品 {result.get('product_ids')}")
    check(0 < len(result.get("title") or "") <= 15, f"[{form}] 标题 ≤15 字")
    check(0 < len(result.get("caption") or "") <= 1000, f"[{form}] 正文 ≤1000 字")
    check(3 <= len(result.get("tags") or []) <= 6, f"[{form}] 话题 3–6 个")
    check(len(result.get("product_ids") or []) >= 1, f"[{form}] 有关联商品")
    check(not result.get("problems"), f"[{form}] 校验无问题", result.get("problems"))

# 保存人工编辑的内容
status, saved = call(f"/api/tasks/{task_id}", "PATCH",
                     {"caption": "首句改短\n第二段自己写的卖点", "tags": ["穿搭", "羽绒服"], "product_ids": ["1090506359491"]})
check(status == 200, "保存人工编辑的正文/话题/商品", status)
status, task = call(f"/api/tasks/{task_id}")
caption = str((task.get("task") or task).get("caption") or "")
check(caption.startswith("首句改短"), "正文已落库", caption.splitlines()[0] if caption else "")

print()
print("全部通过" if not problems else f"有 {len(problems)} 项不通过：{' / '.join(problems)}")
