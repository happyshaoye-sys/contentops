"""图生视频：把买家秀里勾选的图转成一条短视频。

现在接的是**即梦画布 CLI**（`node create video`），因为：
- 它已经在用（同一套 auth/profile/canvas），不需要额外 key；
- 支持多图输入：`m2v` 最多 9 张图，`first_last_frame` 用首帧/首尾帧；
- 和生图共用 `resource upload` / `resource download`，产物落本地。

留了 provider 抽象：以后接 Google Gemini（Veo 的 image-to-video）只要实现
`generate(provider="gemini", ...)` 分支，不动上层调用。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .jimeng_image import JimengError, _cli, download, project_id, upload_reference

DEFAULT_MODEL = "seedance_2.5"
DEFAULT_RATIO = "3:4"
DEFAULT_RESOLUTION = "720p"
DEFAULT_DURATION = 8
MAX_REFS = 9  # m2v 的 image 上限（seedance 2.5）
SUPPORTED_MODES = ("m2v", "first_last_frame", "t2v")

PROVIDERS = ("jimeng", "gemini")


def quote(prompt, resource_ids, *, model=DEFAULT_MODEL, ratio=DEFAULT_RATIO,
          resolution=DEFAULT_RESOLUTION, duration=DEFAULT_DURATION, mode="m2v",
          project=None) -> dict:
    """只报价不生成（--dry-run）。"""
    project = project or project_id()
    arguments = ["node", "create", "video", "--project-id", project, "--mode", mode,
                 "--model", model, "--ratio", ratio, "--resolution", resolution,
                 "--duration", str(duration), "--count", "1", "--title", "买家秀视频",
                 "--dry-run"]
    text = str(prompt or "").strip()
    if text:
        arguments += ["--prompt", text]
    for resource in resource_ids or []:
        arguments += ["--ref", f"res:{resource}"]
    data = _cli(*arguments, timeout=120)
    return {"ok": True, "raw": data, "max_credits": _max_credits(data)}


def generate(prompt, resource_ids, *, model=DEFAULT_MODEL, ratio=DEFAULT_RATIO,
             resolution=DEFAULT_RESOLUTION, duration=DEFAULT_DURATION, mode="m2v",
             title="买家秀视频", project=None, timeout=900) -> dict:
    """跑一条视频，返回 {resource_ids, max_credits, submit_id}。"""
    project = project or project_id()
    refs = [str(item) for item in (resource_ids or []) if str(item or "").strip()]
    if not refs:
        raise JimengError("视频至少需要一张参考图")
    if str(mode) == "t2v":
        refs = []
    if str(mode) not in SUPPORTED_MODES:
        raise JimengError(f"不支持的视频模式：{mode}")
    if len(refs) > MAX_REFS:
        raise JimengError(f"参考图最多 {MAX_REFS} 张，现在 {len(refs)} 张")
    text = str(prompt or "").strip()
    if str(mode) == "t2v" and not text:
        raise JimengError("文生视频必须给提示词")
    arguments = ["node", "create", "video", "--project-id", project, "--mode", mode,
                 "--model", model, "--ratio", ratio, "--resolution", resolution,
                 "--duration", str(duration), "--count", "1",
                 "--title", str(title)[:40], "--run", "--wait",
                 "--timeout", f"{max(60, int(timeout))}s", "--yes"]
    if text:
        arguments += ["--prompt", text]
    for resource in refs:
        arguments += ["--ref", f"res:{resource}"]
    data = _cli(*arguments, timeout=timeout + 120)
    node = data.get("node") or {}
    submit = data.get("submission") or {}
    resource_list = _collect_video_resources(data)
    if not resource_list:
        raise JimengError(f"视频没产出（回执：{json.dumps(data, ensure_ascii=False)[:200]}）")
    return {
        "resource_ids": resource_list,
        "max_credits": _max_credits(data),
        "submit_id": str(submit.get("submitId") or node.get("submitId") or ""),
        "node_id": str(node.get("nodeId") or ""),
    }


def _max_credits(data) -> int:
    text = json.dumps(data, ensure_ascii=False)
    found = re.search(r'"(?:maxCredits|chargedCredits|credits)"\s*:\s*(\d+)', text)
    return int(found.group(1)) if found else 0


def _collect_video_resources(data) -> list:
    """从回执里捞视频资源的 UUID。

    CLI 实测结构（2026-12-01）：
      submission.resources[*].resourceId   ← 最终产物
      node.resources[*]                    ← 节点上的产物（若已回填）
    再兜底按 mediaType=video 递归找。
    """
    out = []

    def push(value):
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)

    submit = data.get("submission") or {}
    for row in submit.get("resources") or []:
        if isinstance(row, dict) and str(row.get("state") or "succeeded") in ("succeeded", "success", ""):
            push(row.get("resourceId") or row.get("resource_id"))
    node = data.get("node") or {}
    for row in node.get("resources") or []:
        if isinstance(row, dict):
            media = str(row.get("mediaType") or row.get("type") or "").lower()
            if media in ("video", "video/mp4", "") or media in ("image",):
                push(row.get("resourceId") or row.get("resource_id") or row.get("id"))
        else:
            push(row)
    if out:
        return out

    def walk(value):
        if isinstance(value, dict):
            media = str(value.get("mediaType") or value.get("type") or "").lower()
            rid = value.get("resourceId") or value.get("resource_id") or ""
            if rid and media in ("video", "video/mp4"):
                push(rid)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(data)
    return out


def generate_gemini(prompt, image_paths, *, model="veo-3.0-generate-001", aspect="3:4",
                    duration=8, api_key="", timeout=900, base="https://generativelanguage.googleapis.com"):
    """Google Gemini / Veo 图生视频（**未实测**，需要 `gemini_api_key`）。

    调用形状（Gemini API predictLongRunning + 轮询 operation）：
      POST {base}/v1beta/models/{model}:predictLongRunning?key=KEY
        {"instances":[{"prompt":..., "image":{"bytesBase64Encoded":..., "mimeType":"image/png"}}],
         "parameters":{"aspectRatio":"3:4","durationSeconds":8,"sampleCount":1}}
      GET  {base}/v1beta/{operationName}?key=KEY   → done 后取 response...generatedSamples[].video.uri
    下载 uri 时同样要带 key。
    """
    key = str(api_key or "").strip()
    if not key:
        raise JimengError("没有 Gemini API key：把 gemini_api_key 写进设置再切到 gemini 通道")
    paths = [Path(item) for item in (image_paths or []) if Path(item).is_file()]
    if not paths:
        raise JimengError("Gemini 图生视频需要一张首帧图")
    import base64
    import time as _time
    import urllib.request

    first = paths[0]
    instance = {"prompt": str(prompt or "").strip() or "镜头缓慢推近，衣料自然摆动"}
    instance["image"] = {"bytesBase64Encoded": base64.b64encode(first.read_bytes()).decode("ascii"),
                         "mimeType": "image/png" if first.suffix.lower() == ".png" else "image/jpeg"}
    body = json.dumps({"instances": [instance],
                       "parameters": {"aspectRatio": aspect, "durationSeconds": int(duration),
                                      "sampleCount": 1}}).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/v1beta/models/{model}:predictLongRunning?key={key}", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        started = json.loads(response.read() or b"{}")
    operation = str(started.get("name") or "")
    if not operation:
        raise JimengError(f"Gemini 没返回 operation：{json.dumps(started, ensure_ascii=False)[:200]}")
    deadline = _time.time() + max(120, int(timeout))
    while _time.time() < deadline:
        _time.sleep(10)
        with urllib.request.urlopen(f"{base}/v1beta/{operation}?key={key}", timeout=120) as response:
            state = json.loads(response.read() or b"{}")
        if state.get("done"):
            payload = state.get("response") or {}
            samples = ((payload.get("generateVideoResponse") or {}).get("generatedSamples")
                       or payload.get("generatedSamples") or [])
            uri = ""
            if samples:
                uri = str(((samples[0] or {}).get("video") or {}).get("uri") or "")
            if not uri:
                raise JimengError(f"Gemini 完成但没有视频 uri：{json.dumps(state, ensure_ascii=False)[:300]}")
            return {"provider": "gemini", "video_uri": uri, "api_key": key,
                    "max_credits": 0, "resource_ids": []}
    raise JimengError("Gemini 图生视频超时")


def download_gemini(uri, target, api_key="") -> dict:
    """下载 Gemini 产出的视频（uri 需要带 key）。"""
    import urllib.request

    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    url = str(uri)
    if "key=" not in url and api_key:
        url = f"{url}{'&' if '?' in url else '?'}key={api_key}"
    with urllib.request.urlopen(url, timeout=600) as response:
        target.write_bytes(response.read())
    return {"path": target, "bytes": target.stat().st_size, "content_type": "video/mp4"}


def make_video_dir(run_id) -> Path:
    from .jimeng_image import ROOT
    folder = ROOT / "data" / "output" / "buyershow" / str(run_id) / "video"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def download_video(resource_id, target, project=None) -> dict:
    """下载视频到本地（复用生图那套 resource download）。"""
    saved = download(resource_id, target, project=project)
    return saved
