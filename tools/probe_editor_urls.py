"""探测「发布作品」编辑器的真实路由：逐个试候选 URL，看哪个页面出现 正文/内容标签/添加商品。

用法：python tools/probe_editor_urls.py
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

CANDIDATES = [
    "https://creator.guanghe.taobao.com/",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/publish",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/post",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/publish-post",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/home",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/note",
    "https://creator.guanghe.taobao.com/page/unify/creation-tool/image-text",
]

KEYWORDS = ("上传图片", "正文", "内容标签", "添加商品", "创作者声明", "立即发布")


def call(path, method="GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def wait(rpa_id, seconds=90):
    conn = sqlite3.connect(r"data/jobs.sqlite3")
    conn.row_factory = sqlite3.Row
    deadline = time.time() + seconds
    while time.time() < deadline:
        time.sleep(2)
        row = conn.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        if row and row["status"] in ("done", "failed"):
            conn.close()
            try:
                return json.loads(row["result"] or "{}")
            except (TypeError, ValueError):
                return {}
    conn.close()
    return {}


results = []
for url in CANDIDATES:
    status, created = call("/api/content/probe", "POST", {"shop": SHOP, "url": url, "enter_editor": False})
    if status != 200:
        print(f"[HTTP {status}] {url} → {created.get('error')}")
        continue
    payload = wait(created["probe_id"])
    facts = payload.get("facts") or {}
    body = str(facts.get("bodySample") or "")
    hits = [word for word in KEYWORDS if word in body]
    inputs = len(facts.get("inputs") or [])
    editors = facts.get("editableCount") or 0
    files = len(facts.get("fileInputs") or [])
    # 也要看返回的完整页面文本里有没有这些词（bodySample 只有 1200 字）
    print(f"{url}\n   → 最终地址 {facts.get('url')}｜输入 {inputs}｜编辑器 {editors}｜上传 {files}"
          f"｜命中 {hits or '无'}")
    results.append({"try": url, "final": facts.get("url"), "inputs": inputs, "editors": editors,
                    "files": files, "hits": hits, "buttons": (facts.get("buttons") or [])[:20]})

best = sorted(results, key=lambda row: (-len(row["hits"]), -row["inputs"]))[:3]
print("\n== 最可能的编辑器页面 ==")
for row in best:
    print(f"  {row['final']} ← 试过 {row['try']}｜命中 {row['hits']}｜输入 {row['inputs']}")
    print(f"    按钮：{row['buttons']}")
with open(r"data/_shots/editor_urls.json", "w", encoding="utf-8") as handle:
    json.dump(results, handle, ensure_ascii=False, indent=2)
print("\n明细已写入 data/_shots/editor_urls.json")
