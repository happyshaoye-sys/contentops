"""体检：淘宝开放平台读取授权配到哪一步（数据回流 / 官方主图都靠它）。

用法：
    python tools/open_check.py                 # 只看凭证与连通性（默认店铺 local）
    python tools/open_check.py <商品ID>        # 顺手真读一次商品（标题/主图/详情图）
    python tools/open_check.py <商品ID> basichouse_jituan

凭证来源（环境变量，中台进程也要有，改完要重启中台）：
    默认店铺 local：TAOBAO_APP_KEY / TAOBAO_APP_SECRET / TAOBAO_SESSION
    其它店铺：      CONTENT_SHOP_<店铺标识大写>_TAOBAO_APP_KEY / _TAOBAO_APP_SECRET / _TAOBAO_SESSION
"""

import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import workflow as flow  # noqa: E402

PRODUCT = sys.argv[1].strip() if len(sys.argv) > 1 else ""
SHOP = sys.argv[2].strip() if len(sys.argv) > 2 else "local"
PREFIX = "" if SHOP == "local" else f"CONTENT_SHOP_{SHOP.upper()}_"


def main():
    print(f"店铺：{SHOP}（环境变量前缀 {PREFIX or '无'}）")
    app_key, secret, session = flow.shop_credentials(SHOP)
    names = ("TAOBAO_APP_KEY", "TAOBAO_APP_SECRET", "TAOBAO_SESSION")
    for name, value in zip(names, (app_key, secret, session)):
        shown = f"{value[:4]}…{value[-4:]}({len(value)} 位)" if value else "未配置"
        print(f"  {PREFIX + name:<52} {shown}")
    if not all((app_key, secret, session)):
        print("\n结论：授权没配全 → 走不了官方读取，「数据回流」只能手工补。")
        print("要做的三步：")
        print("  1) 到 open.taobao.com 用店铺主账号创建应用，拿到 App Key / App Secret")
        print("     （能力包至少要：商品管理-商品查询；数据回流还需要内容/生意参谋的读权限）")
        print("  2) 走「店铺授权」拿 session（access_token），通常是 top 的 oauth 回调或"
              "「千牛服务市场应用授权」")
        print("  3) 把三个值写进环境变量（上面的名字），重启中台，再跑一遍本脚本")
        print("\n临时替代：metrics_daily 可以先手工录 —— POST /api/metrics "
              "{metric_date, shop_id, position_type, published/views/clicks/interactions}"
              "，或在「数据看板」页手工填。")
        return 1
    if not PRODUCT:
        print("\n凭证齐了。给个商品 ID 再跑一次，就能验证接口真的通：")
        print("  python tools/open_check.py 979734579639 " + SHOP)
        return 0
    print(f"\n真读商品 {PRODUCT} …")
    try:
        result = flow.lookup_taobao(PRODUCT, basic=True, credentials=(app_key, secret, session))
    except flow.WorkflowError as error:
        print("失败：", error)
        print("常见原因：session 过期（重新授权）、应用没有「商品查询」权限、IP 白名单没加。")
        return 1
    images = [row for row in result.get("images") or [] if row]
    detail = [row for row in result.get("detail_images") or [] if row]
    print("  标题：", str(result.get("title") or "")[:60])
    print("  货号：", result.get("style_id") or "-")
    print(f"  主图 {len(images)} 张，详情图 {len(detail)} 张")
    if images:
        print("  首图：", str(images[0])[:110])
    print("\n结论：官方读取通道可用（engine 里的 official_read 会因此关闭/打开对应通道）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
