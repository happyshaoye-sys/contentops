"""端到端模拟「读取清单（含面板商品）→ 按商机排队提报」，验证服务端口径。

用临时店铺 simtest，跑完自动清理，不碰真实店铺数据。
用法：D:\\python\\python.exe tools/sim_opportunity.py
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


# 1) 模拟扩展在线：先用服务端返回的期望版本注册心跳，避免版本门禁把测试挡掉
status, hello = call("/api/rpa/heartbeat", "POST", {"client": "simulator", "version": "0.0.1"})
expected = hello.get("expected_version") or "0.0.1"
status, _ = call("/api/rpa/heartbeat", "POST", {"client": "simulator", "version": expected})
check(status == 200, f"心跳注册（模拟扩展 {expected}）")

# 2) 排队读取清单（顺带读面板商品）
cards = ["智性穿搭", "摩卡慕斯风", "格纹西装"]
status, created = call("/api/submissions/discover", "POST", {
    "module": "opportunity", "shop": SHOP, "keywords": "", "sort_by": "需求热度",
    "pages": 2, "read_products": True,
})
check(status == 200, "排队读取清单", created.get("message", ""))
check(created.get("read_products") is True, "读取清单带「顺带读商品」标记")

discover_id = created.get("probe_id")
status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
check(item.get("rpa_id") == discover_id and item.get("action") == "opportunity_discover",
      "扩展领取到读取任务", item.get("action"))
check((item.get("payload") or {}).get("read_products") is True, "任务里带上 read_products",
      (item.get("payload") or {}).get("read_products"))
check((item.get("payload") or {}).get("max_cards") == 12, "任务里带上 max_cards",
      (item.get("payload") or {}).get("max_cards"))

# 3) 回传：卡片 + 面板商品（面板里没有商品 ID，只有标题，跟真实页面一致）
items = [
    {"key": cards[0], "label": cards[0], "labels": 2, "index": 0, "page": 1, "item_ids": [],
     "panel_items": [{"id": "", "title": "百家好毛色简约长袖T恤女秋冬内搭", "disabled": False},
                     {"id": "", "title": "百家好连帽长袖T恤女士秋冬假两件", "disabled": False},
                     {"id": "", "title": "百家好轻薄羽绒半身裙冬季新款", "disabled": True}],
     "panel_quota": "197"},
    {"key": cards[1], "label": cards[1], "labels": 2, "index": 1, "page": 1, "item_ids": [],
     "panel_items": [{"id": "", "title": "百家好双面呢大衣女秋冬高级感", "disabled": False}],
     "panel_quota": "197"},
    {"key": cards[2], "label": cards[2], "labels": 1, "index": 2, "page": 2, "item_ids": [],
     "panel_items": [], "panel_count": 10,
     "panel_quota": "197", "panel_issue": ""},
]
status, result = call(f"/api/rpa/{discover_id}/result", "POST", {
    "state": "ok",
    "message": "读到 3 个商机卡片（2 页），其中 2 个商机读到可提报商品，共 3 条商品行",
    "facts": {"items": items, "pages": 2, "panels": 3, "read_products": True},
})
check(status == 200, "回传读取结果", result.get("message", ""))

status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = {row["target_key"]: row for row in (view.get("rows") or [])}
check(len(rows) == 3, "候选落库 3 条", f"{len(rows)} 条")
check(rows[cards[0]]["match_count"] == 2, "面板商品写成匹配数（已提报的 1 行被排除）",
      rows[cards[0]]["match_count"])
check("可提报" in rows[cards[0]]["note"], "匹配原因写进台账", rows[cards[0]]["note"])
# 解析不到行明细时，用平台「您已选择 N 条数据」兜底，台账里也要有数量
check(rows[cards[2]]["match_count"] == 10, "只给数量时台账也有「能报多少件」",
      rows[cards[2]]["match_count"])
check("已选 10 条" in rows[cards[2]]["note"], "数量来源写进台账", rows[cards[2]]["note"])

# 4) 提报：应当按商机排队，一条任务带该商机的商品标题
status, submitted = call("/api/submissions/submit", "POST", {
    "module": "opportunity", "shop": SHOP, "limit": 10,
})
check(status == 200, "排队提报", submitted.get("message", ""))
check("商机" in str(submitted.get("message", "")), "回执按商机计数", submitted.get("message", ""))

status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
payload = item.get("payload") or {}
check(item.get("action") == "opportunity_submit", "扩展领取到商机提报任务", item.get("action"))
check(payload.get("target_key") == cards[0], "先提标签多的商机", payload.get("target_key"))
check(len(payload.get("product_titles") or []) == 2, "任务带上该商机的商品标题",
      payload.get("product_titles"))
check(int(payload.get("limit") or 0) >= 1, "任务带上每商机提报上限", payload.get("limit"))

# 5) 回传提报结果
status, result = call(f"/api/rpa/{item['rpa_id']}/result", "POST", {
    "state": "submitted",
    "message": "提报 2 个商品：提报成功；已勾选 2/2 个商品（面板共 3 行）；提交前额度剩余 197 件",
})
check(status == 200, "回传提报结果", result.get("message", ""))
status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = {row["target_key"]: row for row in (view.get("rows") or [])}
check(rows[cards[0]]["status"] == "submitted", "台账状态变成已提报待审核", rows[cards[0]]["status"])

# 6) 清理临时店铺数据
connection = sqlite3.connect(r"data/jobs.sqlite3")
for table in ("submissions", "rpa_queue", "execution_logs", "alerts"):
    try:
        connection.execute(f"DELETE FROM {table} WHERE shop_id=?", (SHOP,))
    except sqlite3.OperationalError:
        pass
connection.commit()
left = connection.execute("SELECT COUNT(*) FROM submissions WHERE shop_id=?", (SHOP,)).fetchone()[0]
connection.close()
check(left == 0, "清理临时数据", f"残留 {left} 条")

print()
print("全部通过" if not problems else f"有 {len(problems)} 项不通过：{' / '.join(problems)}")
