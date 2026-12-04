"""给扩展 manifest 加 cookies 权限与 h5api host，并把版本升到指定值。"""

import json

PATH = r"product-page-extension/manifest.json"
with open(PATH, encoding="utf-8") as handle:
    data = json.load(handle)

if "cookies" not in data["permissions"]:
    data["permissions"].append("cookies")
for host in ("https://h5api.m.taobao.com/*", "https://*.taobao.com/*"):
    if host not in data["host_permissions"]:
        data["host_permissions"].append(host)
data["version"] = "2.28.0"

with open(PATH, "w", encoding="utf-8") as handle:
    json.dump(data, handle, ensure_ascii=False, indent=2)
print("version:", data["version"])
print("permissions:", data["permissions"])
print("hosts:", len(data["host_permissions"]))
