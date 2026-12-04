"""一键探针：用 JS 定位「视频」格并点开抽屉，导出抽屉 HTML。

省得每次手拼坐标：按表头找到「视频」列的下标，再点第一行数据里该列的图标。
"""

import json
import subprocess
import sys

CLICK_JS = (
    "(()=>{const rows=[...document.querySelectorAll('.next-table-row')];"
    "const head=rows.find(r=>/卖点介绍/.test(r.innerText)&&/视频/.test(r.innerText));"
    "if(!head)return null;"
    "const idx=[...head.querySelectorAll('.next-table-cell')].findIndex(c=>c.innerText.trim().startsWith('视频'));"
    "const body=rows.filter(r=>/ID\\s?\\d{6,}/.test(r.innerText));"
    "const row=body[0];if(!row||idx<0)return null;"
    "const cell=[...row.querySelectorAll('.next-table-cell')][idx];"
    "return cell?(cell.querySelector('i,svg,img')||cell):null})()"
)

URL = "https://qn.taobao.com/home.htm/material-center/material-management?tab=basic"


def main():
    dump_text = sys.argv[1] if len(sys.argv) > 1 else "该商品素材"
    command = [sys.executable, "tools/probe_client.py", "--url", URL,
               "--click-js", CLICK_JS, "--dump-text", dump_text, "--wait", "3"]
    print("=>", " ".join(command[:2]), "...")
    subprocess.run(command, check=False)
    print(json.dumps({"click_js": CLICK_JS}, ensure_ascii=False))


if __name__ == "__main__":
    main()
