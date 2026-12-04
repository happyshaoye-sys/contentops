"""本机脚本调中台 API 的小工具：自动带上 X-Contentops-Key，免去每次登录。

中台有登录闸门之后，脚本直连 HTTP 会被 401。这里读 `data/api.key`（中台首次启动时自动生成），
把它放进请求头即可；网页 UI 仍然要求账号密码登录。

用法：
    from localapi import open_json, request
    data = open_json("http://127.0.0.1:18765/api/overview")
"""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY_FILE = ROOT / "data" / "api.key"


def key() -> str:
    try:
        return KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def headers(extra=None):
    out = {"Accept": "application/json", "X-Contentops-Key": key()}
    out.update(extra or {})
    return out


def request(url, data=None, method="GET", headers_extra=None, timeout=30):
    merged = headers(headers_extra)
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        merged.setdefault("Content-Type", "application/json")
        method = method or "POST"
    req = urllib.request.Request(url, data=body, method=method, headers=merged)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, json.loads(response.read() or b"{}")


def open_json(url, data=None, method="GET", timeout=30):
    return request(url, data=data, method=method, timeout=timeout)[1]
