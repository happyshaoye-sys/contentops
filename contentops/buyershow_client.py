"""买家秀 · 平台后端客户端（素材大师自家后端 app.petermiao1996.top）。

中台持 token 直连，执行端只负责淘宝侧 RPA。契约来自实机探测（2026-11-30）：
  GET  /api/me                         → balance_points / buyer_show_grid4_points
  POST /api/upload?classify=false      multipart 字段 file → {input_oss_key}
  POST /api/buyer-show/scene-plan      → {scenes:[{zh,en,axes,custom}], product, unit_points}
  POST /api/buyer-show/grid4           → {task_id, set_id, reused, unit_points}
  GET  /api/tasks/{task_id}            → status done|failed|running, output_image_oss_keys[]
  POST /api/search-material/copy       → {variants:[{title,body,topics}]}
  GET  /api/image/{key}?raw=1          → 图字节
"""

from __future__ import annotations

import json
import mimetypes
import os
import uuid
import urllib.error
import urllib.request

DEFAULT_ORIGIN = "https://app.petermiao1996.top"
TIMEOUT = 60
COPY_TIMEOUT = 15


class PlatformError(RuntimeError):
    """调用平台后端失败；code 用于上层决定重试策略。"""

    def __init__(self, message, code="", retryable=False, status=0):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status = status


def _request(origin, token, path, method="GET", body=None, raw=None,
             content_type="application/json", timeout=TIMEOUT):
    url = origin.rstrip("/") + path
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = content_type
    elif body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
            return json.loads(payload.decode("utf-8")) if payload else {}
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")[:400]
        message = text
        try:
            parsed = json.loads(text)
            message = str(parsed.get("detail") or parsed.get("error") or parsed.get("message") or text)
        except (json.JSONDecodeError, AttributeError):
            pass
        code = "NO_TOKEN" if error.code == 401 else f"HTTP_{error.code}"
        raise PlatformError(f"{path} HTTP {error.code}：{message[:200]}", code=code,
                            retryable=error.code in (429, 500, 502, 503, 504),
                            status=error.code) from None
    except urllib.error.URLError as error:
        raise PlatformError(f"{path} 网络错误：{error.reason}", code="NETWORK",
                            retryable=True) from None
    except TimeoutError:
        raise PlatformError(f"{path} 超时（{timeout}s）", code="TIMEOUT", retryable=True) from None


def me(origin, token):
    data = _request(origin, token, "/api/me")
    return {
        "balance": int(data.get("balance_points") or 0),
        "unit_points": int(data.get("buyer_show_grid4_points") or 4),
        "unlimited": bool(data.get("unlimited")),
        "display_name": str(data.get("display_name") or ""),
    }


def _multipart(field, filename, content, mime):
    boundary = f"----dsh{uuid.uuid4().hex}"
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + content + tail, f"multipart/form-data; boundary={boundary}"


def upload_image(origin, token, source):
    """把本地文件或 http(s) 图片传成 input_oss_key。source 可以是路径或 URL。"""
    if str(source).startswith(("http://", "https://")):
        with urllib.request.urlopen(source, timeout=TIMEOUT) as response:
            content = response.read()
        mime = response.headers.get("Content-Type") or "image/jpeg"
        filename = os.path.basename(str(source).split("?")[0]) or "main.jpg"
    else:
        path = str(source)
        if not os.path.isfile(path):
            raise PlatformError(f"找不到主图文件：{path}", code="NO_FILE")
        with open(path, "rb") as handle:
            content = handle.read()
        mime = mimetypes.guess_type(path)[0] or "image/jpeg"
        filename = os.path.basename(path) or "main.jpg"
    body, content_type = _multipart("file", filename, content, mime)
    data = _request(origin, token, "/api/upload?classify=false", method="POST",
                    raw=body, content_type=content_type)
    key = str(data.get("input_oss_key") or "")
    if not key:
        raise PlatformError("上传返回缺 input_oss_key", code="UPLOAD_FAIL")
    return key


def _clean_prompt(value):
    """用户补充词归一：None/空 → None（不能变成字符串 "None"，后端会把它当自定义场景用）。"""
    if value is None:
        return None
    text = str(value).strip()[:500]
    return text or None


def scene_plan(origin, token, input_oss_key, item_id, count, prompts=None, style="product",
               run_id=""):
    """场景规划：返回 count 条 {zh,en,axes} + product 元信息。条数不足即视为失败。"""
    values = [_clean_prompt(value) for value in (prompts or [])][:count]
    while len(values) < count:
        values.append(None)
    body = {
        "image_oss_key": input_oss_key,
        "item_id": str(item_id),
        "count": int(count),
        "prompts": values,
        "run_id": str(run_id),
        "style": style,
    }
    data = _request(origin, token, "/api/buyer-show/scene-plan", method="POST", body=body)
    scenes = data.get("scenes") or []
    if len(scenes) != count:
        raise PlatformError(f"场景数量不完整（拿到 {len(scenes)}，需要 {count}）",
                            code="SCENE_INCOMPLETE", retryable=True)
    return {
        "scenes": scenes,
        "product": data.get("product") or {},
        "source": data.get("source") or "",
        "unit_points": int(data.get("unit_points") or 4),
    }


def grid4(origin, token, request_body):
    """建单出图（一单固定 4 张）→ {task_id, set_id, unit_points}。"""
    data = _request(origin, token, "/api/buyer-show/grid4", method="POST", body=request_body)
    task_id = str(data.get("task_id") or "")
    if not task_id:
        raise PlatformError("建单结果缺少 task_id", code="SERVICE_UPGRADING", retryable=True)
    return {
        "task_id": task_id,
        "set_id": str(data.get("set_id") or ""),
        "reused": bool(data.get("reused")),
        "unit_points": int(data.get("unit_points") or 4),
    }


def task(origin, token, task_id):
    """轮询任务：status=running|done|failed。"""
    data = _request(origin, token, f"/api/tasks/{task_id}")
    status = str(data.get("status") or "running")
    keys = [str(key) for key in (data.get("output_image_oss_keys") or [])]
    charged = data.get("charged_points")
    if charged is None:
        charged = data.get("chargedPoints")
    if charged is None:
        charged = data.get("actual_points")
    return {
        "status": status,
        "image_keys": keys,
        "charged_points": None if charged is None else int(charged),
        "error": str(data.get("error_message") or ""),
        "engine_used": str(data.get("engine_used") or ""),
        "requested_engine": str(data.get("requested_engine") or ""),
    }


def copy(origin, token, input_oss_key, *, timeout=COPY_TIMEOUT):
    """按主图取文案候选 → [{title, body, topics}]。"""
    data = _request(origin, token, "/api/search-material/copy", method="POST",
                    body={"image_oss_key": input_oss_key}, timeout=timeout)
    if not isinstance(data, dict):
        return []
    variants = data.get("variants") or []
    if not isinstance(variants, list):
        return []
    out = []
    for item in variants:
        if not isinstance(item, dict):
            continue
        raw_topics = item.get("topics")
        if isinstance(raw_topics, list):
            topics = [str(tag).strip()[:40] for tag in raw_topics if str(tag).strip()][:10]
        elif isinstance(raw_topics, str):
            # 后端给的是字符串（"#显瘦牛仔裤 #阔腿"）：按 # 切，别按字符切
            topics = [tag.strip()[:40] for tag in raw_topics.replace("#", " #").split()
                      if tag.strip() and tag.strip() != "#"][:10]
        else:
            topics = []
        out.append({
            "title": str(item.get("title") or "")[:60],
            "body": str(item.get("body") or "")[:1000],
            "topics": topics,
        })
    return out


def image_bytes(origin, key, timeout=TIMEOUT):
    url = origin.rstrip("/") + f"/api/image/{key}?raw=1"
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def image_url(origin, key):
    return origin.rstrip("/") + f"/api/image/{key}"


def local_image_url(key):
    """走中台同源代理（页面 CSP 只允许 'self'，外域图会被拦）。"""
    from urllib.parse import quote
    return f"/api/buyershow/image?key={quote(str(key), safe='')}"
