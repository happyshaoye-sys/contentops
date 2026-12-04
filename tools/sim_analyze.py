"""端到端模拟：验证「读取清单 → 分析匹配」在服务端的处理（用临时店铺 simtest，跑完自动清理）。

用法：D:\\python\\python.exe tools/sim_analyze.py
"""

import json
import sqlite3
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
SHOP = "simtest"
UA = {"Content-Type": "application/json; charset=utf-8"}


def call(path, method="GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method, headers=UA)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8") or "{}"
        return error.code, json.loads(raw)


problems = []


def check(ok, name, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' · ' + str(extra)) if extra else ''}")
    if not ok:
        problems.append(name)


# 1) 假装扩展在线且版本够新
status, _ = call("/api/rpa/heartbeat", "POST", {"client": "simulator", "version": "2.11.0"})
check(status == 200, "心跳注册（模拟扩展 2.11.0）")

# 2) 读取清单：故意给 3 个商机各 3 条重复（模拟旧的重复命中），验证去重与写入
cards = ["白鸭绒短款排骨羽绒服", "环保皮草短款外套", "迷笛半身裙"]
items = [{"key": title, "label": title, "submitted": False, "labels": 2, "index": i * 3 + k,
          "item_ids": [], "textSample": f"{title} 首猜扶持 新品专属扶持 +5 发新品 提报 详情"}
         for i, title in enumerate(cards) for k in range(3)]
status, created = call("/api/submissions/discover", "POST",
                       {"module": "opportunity", "shop": SHOP, "keywords": "", "sort_by": "需求热度", "pages": 2})
check(status == 200, "排队读取清单", created.get("message", created))
probe_id = created.get("probe_id")

status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
check(item.get("rpa_id") == probe_id and item.get("action") == "opportunity_discover",
      "扩展领取到读取任务", item.get("action"))

status, result = call(f"/api/rpa/{probe_id}/result", "POST", {
    "state": "ok", "message": "读到 9 个商机卡片（2 页，排序=需求热度）",
    "facts": {"items": items, "pages": 2, "filters": ["排序=需求热度"]},
})
check(status == 200, "回传读取结果", result.get("message", result))

status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = view.get("rows") or []
check(len(rows) == len(cards), "候选去重后条数正确", f"{len(rows)} 条（期望 {len(cards)}）")

# 3) 分析匹配：扩展应当拿到 max_pages
status, started = call("/api/submissions/analyze", "POST", {"module": "opportunity", "shop": SHOP})
check(status == 200, "排队分析匹配", started.get("message", started))
analyze_id = started.get("probe_id")
status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
check(item.get("rpa_id") == analyze_id and item.get("action") == "opportunity_analyze",
      "扩展领取到分析任务", item.get("action"))
check((item.get("payload") or {}).get("max_pages") == 3, "分析任务带翻页上限",
      (item.get("payload") or {}).get("max_pages"))

status, result = call(f"/api/rpa/{analyze_id}/result", "POST", {
    "state": "ok", "message": "翻了 2 页，读了 3 个商机，共 2 条可提报商品行",
    "facts": {"targets": [
        {"key": cards[0], "items": [{"id": "1098088641640", "title": "百家好针织拼接连帽羽绒外套女短款", "disabled": False}],
         "page": 1, "via": "抽屉", "quota": "198", "issue": ""},
        {"key": cards[1], "items": [{"id": "1096742514655", "title": "百家好设计感毛球装饰连帽卫衣", "disabled": False}],
         "page": 2, "via": "提报页", "quota": "198", "issue": ""},
        {"key": cards[2], "items": [], "page": 0, "via": "",
         "issue": "翻了 3 页也没找到这个商机卡片：候选是上一次读取的，页面内容可能已经变了，请先重新「读取清单」"},
    ]},
})
check(status == 200, "回传分析结果", result.get("message", result))

status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = {row["target_key"]: row for row in (view.get("rows") or [])}
matched = [key for key, row in rows.items() if row["match_count"]]
check(len(matched) == 2, "匹配数写回台账", f"{len(matched)} 个商机有商品")
check(rows[cards[0]]["note"].startswith("平台配对"), "命中原因写进台账", rows[cards[0]]["note"])
check("翻了 3 页也没找到" in rows[cards[2]]["note"], "未命中的原因写进台账", rows[cards[2]]["note"])
job = view.get("analyze_job") or {}
check(job.get("status") == "done", "分析任务状态 done", job.get("status"))

# 4) 清理本次测试数据（只删临时店铺 simtest，不碰真实店铺）
connection = sqlite3.connect(r"data/jobs.sqlite3")
for table, column in (("submissions", "shop_id"), ("rpa_queue", "shop_id"),
                      ("execution_logs", "shop_id"), ("alerts", "shop_id")):
    try:
        connection.execute(f"DELETE FROM {table} WHERE {column}=?", (SHOP,))
    except sqlite3.OperationalError as error:
        print(f"     清理 {table} 跳过：{error}")
connection.commit()
left = connection.execute("SELECT COUNT(*) FROM submissions WHERE shop_id=?", (SHOP,)).fetchone()[0]
connection.close()
check(left == 0, "清理临时数据", f"残留 {left} 条")

print()
print("全部通过" if not problems else f"有 {len(problems)} 项不通过：{' / '.join(problems)}")
