"""给本机脚本自动加 `X-Contentops-Key` 请求头（中台有登录闸门后，脚本直连不会 401）。

用法：在任何要调 http://127.0.0.1:18765 的工具里，放在 import 段最前面：

    import _keyboot  # noqa: F401

它同时兼容两种写法：
  - `urllib.request.Request(url, headers={...})` → 补一个头；
  - `urllib.request.urlopen("http://...")` 直接传字符串 → 内部包一层 Request 再补头。

只影响当前进程发出的 urllib 请求，不改变中台对浏览器的登录要求。
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

_KEY_FILE = Path(__file__).resolve().parents[1] / "data" / "api.key"
_HEADER = "X-Contentops-Key"


def key() -> str:
    try:
        return _KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def install() -> None:
    if getattr(urllib.request.urlopen, "_contentops_keyed", False):
        return
    original_request = urllib.request.Request.__init__
    original_open = urllib.request.urlopen

    def patched_request(self, *args, **kwargs):
        current = key()
        if current:
            if "headers" in kwargs:
                headers = dict(kwargs.get("headers") or {})
                headers.setdefault(_HEADER, current)
                kwargs["headers"] = headers
            elif len(args) >= 6 and isinstance(args[5], dict):
                headers = dict(args[5])
                headers.setdefault(_HEADER, current)
                args = args[:5] + (headers,)
        return original_request(self, *args, **kwargs)

    def patched_open(url, data=None, timeout=None, *args, **kwargs):
        current = key()
        if current and isinstance(url, str):
            request = urllib.request.Request(url, data=data, headers={_HEADER: current})
            if timeout is None:
                return original_open(request, *args, **kwargs)
            return original_open(request, timeout=timeout, *args, **kwargs)
        if timeout is None:
            return original_open(url, data=data, *args, **kwargs)
        return original_open(url, data=data, timeout=timeout, *args, **kwargs)

    urllib.request.Request.__init__ = patched_request
    urllib.request.urlopen = patched_open
    urllib.request.urlopen._contentops_keyed = True


install()
