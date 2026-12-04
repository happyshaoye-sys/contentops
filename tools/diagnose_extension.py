"""诊断「浏览器扩展未连接」：一条命令看清是中台没起来、扩展没加载、还是版本不对。

用法：
    python tools/diagnose_extension.py

它会检查：
  1. 中台进程是否在跑（/api/health）
  2. 扩展最近一次心跳（/api/rpa/info：online / version / age_seconds）
  3. 中台期望的扩展版本 vs 扩展实际版本（不一致会被要求重载，且不会领任务）
  4. 包里的扩展清单版本（product-page-extension/manifest.json）
  5. 最近 10 条与心跳/领取相关的执行日志
最后按结论给出下一步。退出码 0 = 连接正常，1 = 有问题。
"""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:18765"


def http(path, timeout=5):
    request = urllib.request.Request(BASE + path, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, {}
    except Exception as error:  # noqa: BLE001
        return 0, {"_error": str(error)[:120]}


def main():
    print("== 1. 中台进程 ==")
    code, health = http("/api/health")
    if code != 200:
        print(f"  ❌ 连不上 {BASE}/api/health（{health.get('_error') or 'HTTP ' + str(code)}）")
        print("     → 先双击「启动中台.cmd」把中台跑起来；窗口里要出现 [OK] server healthy")
        return 1
    print(f"  ✅ 中台在线：{health.get('version')}｜{health.get('time')}")

    print("\n== 2. 扩展心跳 ==")
    code, info = http("/api/rpa/info")
    rpa = (info or {}).get("rpa") or {}
    expected = (info or {}).get("expected_version") or ""
    online = bool(rpa.get("online"))
    age = rpa.get("age_seconds")
    version = rpa.get("version") or ""
    if online:
        print(f"  ✅ 已连接：扩展 {version}｜最近心跳 {age} 秒前｜reason={rpa.get('reason') or '-'}")
    else:
        print(f"  ❌ 未连接｜reason={rpa.get('reason') or '-'}｜中台期望版本 {expected}")
        print(f"     /api/rpa/info 原始返回：{json.dumps(info, ensure_ascii=False)[:200]}")

    print("\n== 3. 版本对齐 ==")
    manifest = ROOT / "product-page-extension" / "manifest.json"
    local_version = ""
    try:
        local_version = json.loads(manifest.read_text(encoding="utf-8")).get("version", "")
    except Exception:  # noqa: BLE001
        pass
    print(f"  包里扩展清单：{local_version or '读不到'}｜中台要求：{expected}｜扩展实际：{version or '(未连上)'}")
    if online and version != expected:
        print("  ❌ 版本不一致：扩展会在下一次心跳自动重载；也可以在 chrome://extensions 点刷新图标")

    print("\n== 4. 最近心跳 / 领取记录 ==")
    db_path = ROOT / "data" / "jobs.sqlite3"
    if not db_path.is_file():
        print("  (还没有数据库：中台可能没启动过)")
    else:
        connection = sqlite3.connect(db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT action, status, detail, created_at FROM execution_logs"
            " WHERE action LIKE '%心跳%' OR action LIKE '%心跳%' OR action LIKE '%领取%'"
            " OR action LIKE '%RPA%' ORDER BY created_at DESC LIMIT 10").fetchall()
        if not rows:
            print("  (心跳本身不写执行日志；扩展已连上时这里为空是正常的)"
                  if online else "  (没有心跳类日志：说明扩展一次都没连上过)")
        for row in rows:
            print(f"  {row['created_at']} {row['action']} {row['status']} "
                  f"{str(row['detail'])[:70]}")
        connection.close()

    print("\n== 结论 ==")
    if not online:
        print("""  扩展没有发心跳，按顺序排查：
  1) Chrome 里是否真的加载了扩展：地址栏进 chrome://extensions，找「内容运营中台 · 集团店执行端」，
     版本应为 %s，且没有红色「错误」字样；没有就点「加载已解压的扩展程序」选包里的 product-page-extension。
  2) **Chrome 必须完全退出后**再双击「启动中台.cmd」：
     Chrome 已经在运行时，--load-extension 参数会被忽略（这是最常见的坑，托盘里的后台进程也算运行）。
  3) 点扩展图标打开侧栏，确认「中台地址」= http://127.0.0.1:18765（端口不一致就改成这个再保存）。
  4) 侧栏里点一次「重新连接/刷新」，然后等 30 秒（心跳周期 30s）再回来看这一页。
  5) 若 chrome://extensions 里该扩展显示「Service Worker (无效)」，点「服务工作进程」旁的「检查」看报错。""" % (expected or "3.78.1"))
        return 1
    if version != expected:
        print("  扩展已连上但版本不一致：去 chrome://extensions 点该扩展的刷新图标，然后等 30 秒。")
        return 1
    print("  ✅ 连接正常，可以正常点击「读平台 token」等操作。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
