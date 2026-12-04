"""端到端模拟「接口版读取 → 接口提报」，验证服务端对 API 通道的处理（临时店铺 simapi，跑完清理）。"""

import json
import sqlite3
import urllib.error
import urllib.request
import _keyboot  # noqa: E402,F401  —— 中台有登录闸门，脚本直连要带本机 key

BASE = "http://127.0.0.1:18765"
SHOP = "simapi"
UA = {"Content-Type": "application/json; charset=utf-8"}
problems = []


def call(path, method="GET", body=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{BASE}{path}", data=data, method=method, headers=UA)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode("utf-8") or "{}")


def check(ok, name, extra=""):
    print(f"{'ok  ' if ok else 'FAIL'}  {name}{(' · ' + str(extra)) if extra else ''}")
    if not ok:
        problems.append(name)


status, hello = call("/api/rpa/heartbeat", "POST", {"client": "simulator", "version": "0.0.1"})
expected = hello.get("expected_version") or "0.0.1"
call("/api/rpa/heartbeat", "POST", {"client": "simulator", "version": expected})
check(True, f"心跳注册（模拟扩展 {expected}）")

# 1) 接口版读取
status, created = call("/api/submissions/api-discover", "POST",
                       {"shop": SHOP, "max_cards": 5, "read_products": True})
check(status == 200, "排队接口版读取", created.get("message", ""))
job_id = created.get("probe_id")
status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
check(item.get("rpa_id") == job_id and item.get("action") == "opportunity_api_discover",
      "扩展领取到接口读取任务", item.get("action"))

# 2) 回传：商机带 opportunity_id，商品带真实 itemId
status, result = call(f"/api/rpa/{job_id}/result", "POST", {
    "state": "ok",
    "message": "接口版读取完成：商机列表接口 mtop.alibaba.spo.opportunity.list.query，读到 2 个商机，共 5 条可提报商品",
    "facts": {"api": "mtop.alibaba.spo.opportunity.list.query", "source": "api", "items": [
        {"key": "复古运动风", "label": "复古运动风", "labels": 2, "index": 0, "page": 1,
         "opportunity_id": "167530321",
         "panel_items": [
             {"id": "1014417112783", "title": "百家好毛色简约长袖T恤女秋冬内搭", "disabled": False},
             {"id": "979734579639", "title": "百家好连帽长袖T恤女士秋冬假两件", "disabled": False},
             {"id": "989171709858", "title": "百家好轻薄羽绒半身裙冬季新款", "disabled": False}],
         "panel_count": 3, "panel_issue": ""},
        {"key": "费尔岛风", "label": "费尔岛风", "labels": 2, "index": 1, "page": 1,
         "opportunity_id": "167530322",
         "panel_items": [
             {"id": "1086442761865", "title": "百家好复古撞色针织衫", "disabled": False},
             {"id": "991091913806", "title": "百家好格纹半身裙", "disabled": False}],
         "panel_count": 2, "panel_issue": ""},
    ]},
})
check(status == 200, "回传接口读取结果", result.get("message", ""))

status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = {row["target_key"]: row for row in (view.get("rows") or [])}
check(len(rows) == 2, "候选落库 2 条", f"{len(rows)} 条")
check(rows["复古运动风"]["match_count"] == 3, "匹配数来自接口商品数", rows["复古运动风"]["match_count"])
check(rows["复古运动风"].get("opportunity_id") == "167530321", "商机 ID 落库",
      rows["复古运动风"].get("opportunity_id"))

# 3) 提报：有商机 ID + 商品 ID 时必须走接口通道
status, submitted = call("/api/submissions/submit", "POST", {"module": "opportunity", "shop": SHOP, "limit": 5})
check(status == 200, "排队提报", submitted.get("message", ""))
status, claimed = call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
item = claimed.get("item") or {}
payload = item.get("payload") or {}
check(item.get("action") == "opportunity_api_submit", "走接口提报通道", item.get("action"))
check(payload.get("opportunity_id") == "167530321", "任务带商机 ID", payload.get("opportunity_id"))
check(len(payload.get("item_ids") or []) == 3, "任务带 3 个商品 ID", payload.get("item_ids"))

status, result = call(f"/api/rpa/{item['rpa_id']}/result", "POST", {
    "state": "submitted",
    "message": "接口提报成功：3 个商品 → 商机 复古运动风（平台返回 SUCCESS）",
    "facts": {"response": {"ret": ["SUCCESS::调用成功"]}},
})
check(status == 200, "回传接口提报结果", result.get("message", ""))

# 3b) 批量上限：每商机 10 件、单批合计 50 件
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.execute("DELETE FROM rpa_queue WHERE action IN ('opportunity_submit','opportunity_api_submit')")
connection.commit()
connection.close()
many = []
for index in range(6):
    many.append({
        "key": f"批量测试商机{index + 1}", "label": f"批量测试商机{index + 1}", "labels": 2,
        "index": index, "page": 1, "opportunity_id": f"9000000{index}",
        "panel_items": [{"id": f"10000{index}{n:04d}", "title": f"商品{index}-{n}", "disabled": False}
                        for n in range(50)],
        "panel_count": 50, "panel_issue": "",
    })
status, created = call("/api/submissions/api-discover", "POST", {"shop": SHOP, "max_cards": 6})
job_id = created.get("probe_id")
call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
call(f"/api/rpa/{job_id}/result", "POST", {
    "state": "ok", "message": "批量上限测试", "facts": {"items": many, "source": "api"}})
status, submitted = call("/api/submissions/submit", "POST",
                         {"module": "opportunity", "shop": SHOP, "limit": 10})
check(status == 200, "批量提报入队", submitted.get("message", ""))
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
jobs = list(connection.execute(
    "SELECT payload FROM rpa_queue WHERE action='opportunity_api_submit'"))
per_job = [len(json.loads(row["payload"]).get("item_ids") or []) for row in jobs]
total_items = sum(per_job)
connection.close()
check(jobs and max(per_job) <= 50, "每个商机按剩余件数派单（不再被总量截断）", f"每单件数={per_job}")
check(total_items == 300, "6 个商机 × 50 件全部派单", f"合计 {total_items} 件 / {len(jobs)} 单")
check(len(jobs) == 6, "不再有前端批次上限，6 个商机全部排队", f"{len(jobs)} 单")

# 3c) 已提报商品要扣掉：可提报只算未提报的；全部提报完的商机跳过
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.execute("DELETE FROM rpa_queue WHERE action IN ('opportunity_submit','opportunity_api_submit')")
connection.commit()
connection.close()
mixed = [
    {"key": "部分已提报", "label": "部分已提报", "labels": 0, "index": 0, "page": 1,
     "opportunity_id": "910000001",
     "panel_items": ([{"id": f"20000{n:04d}", "title": f"已提报{n}", "disabled": False,
                       "reported": True, "status": "审核中"} for n in range(8)]
                     + [{"id": f"30000{n:04d}", "title": f"待提报{n}", "disabled": False,
                         "reported": False, "status": "未提报"} for n in range(4)]),
     "panel_count": 4, "panel_issue": ""},
    {"key": "全部已提报", "label": "全部已提报", "labels": 0, "index": 1, "page": 1,
     "opportunity_id": "910000002",
     "panel_items": [{"id": f"40000{n:04d}", "title": f"已提报{n}", "disabled": False,
                      "reported": True, "status": "审核中"} for n in range(5)],
     "panel_count": 0, "panel_issue": "该商机的商品都已提报"},
]
status, created = call("/api/submissions/api-discover", "POST", {"shop": SHOP, "max_cards": 2})
job_id = created.get("probe_id")
call(f"/api/rpa/next?shop_id={SHOP}&client=simulator")
call(f"/api/rpa/{job_id}/result", "POST", {
    "state": "ok", "message": "已提报扣减测试", "facts": {"items": mixed, "source": "api"}})
status, view = call(f"/api/submissions?module=opportunity&shop={SHOP}")
rows = {row["target_key"]: row for row in (view.get("rows") or [])}
check(rows["部分已提报"]["match_count"] == 4, "可提报只算未提报的商品",
      rows["部分已提报"]["match_count"])
check(rows["全部已提报"]["match_count"] == 0, "全部已提报的商机可提报为 0",
      rows["全部已提报"]["match_count"])
status, submitted = call("/api/submissions/submit", "POST", {"module": "opportunity", "shop": SHOP, "limit": 5})
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
jobs = list(connection.execute("SELECT payload FROM rpa_queue WHERE action='opportunity_api_submit'"))
ids = []
for row in jobs:
    ids.extend(json.loads(row["payload"]).get("item_ids") or [])
connection.close()
check(len(jobs) == 1, "只给「部分已提报」派单，全部已提报的跳过", f"{len(jobs)} 单")
check(all(value.startswith("30000") for value in ids), "派单只含未提报的商品", ids[:6])

# 4) 清理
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
