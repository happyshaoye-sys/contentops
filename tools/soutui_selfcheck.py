"""排队一条「搜推图文」任务（默认只填不提交，用来看质量角标 / 验证抽屉填充）。

用法（普通终端，别加管道）：
    D:\\python\\python.exe tools\\soutui_selfcheck.py <run_id> <商品ID> <第几篇> [--commit]

    --commit 真的点「确认」发布（默认不点：只填不发，不扣积分、不发表）

跑完去中台「任务回执」看那步「质量预检」：
    `共 N 张，未发现质量角标`  或  `2/6 张命中「疑似劣质AI」：第3张、第4张`
等任务跑完再看回执全步骤：tools/_wait_rpa.py <rpa_id>
"""
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18765"


def api_key():
    path = ROOT / "data" / "api.key"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def main():
    args = [item for item in sys.argv[1:] if not item.startswith("--")]
    commit = "--commit" in sys.argv[1:]
    if len(args) < 3:
        print(__doc__)
        return 1
    run_id, product_id, idx = args[0], args[1], int(args[2])
    payload = {"run_id": run_id, "product_id": product_id, "idx": idx,
               "dry_run": not commit, "picks": None}
    request = urllib.request.Request(
        f"{BASE}/api/buyershow/soutui-image",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Contentops-Key": api_key()},
        method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        print(response.read().decode("utf-8", "replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
