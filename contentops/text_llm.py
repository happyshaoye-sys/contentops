"""Gemini 文本通道（OpenAI 风格不需要，直接调 Google Generative Language API）。

用途：给「场景规划 / 文案生成」兜一层大模型，规则版永远保底。
配置（settings）：
  gemini_api_key     —— API key（AQ.xxx 或 AIza.xxx）
  gemini_text_model  —— 默认 gemini-flash-lite-latest（实测可用；gemini-pro-latest 免费额度易耗尽）
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import db

BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-flash-lite-latest"


class LlmError(RuntimeError):
    pass


def api_key(connection) -> str:
    return str(db.get_setting(connection, "gemini_api_key", "") or "").strip()


def model_of(connection) -> str:
    return str(db.get_setting(connection, "gemini_text_model", DEFAULT_MODEL) or DEFAULT_MODEL).strip()


def available(connection) -> bool:
    return bool(api_key(connection))


def _call(connection, prompt, *, system="", timeout=90, max_tokens=2048):
    key = api_key(connection)
    if not key:
        raise LlmError("没有 gemini_api_key")
    model = model_of(connection)
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.9, "maxOutputTokens": int(max_tokens)},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    request = urllib.request.Request(
        f"{BASE}/models/{model}:generateContent",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-goog-api-key": key})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            detail = ""
        raise LlmError(f"HTTP {error.code}：{detail}") from None
    except Exception as error:  # noqa: BLE001
        raise LlmError(str(error)[:200]) from None
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
    text = "".join(str(part.get("text") or "") for part in parts).strip()
    if not text:
        raise LlmError(f"空回包：{json.dumps(data, ensure_ascii=False)[:160]}")
    return text


def complete_json(connection, prompt, *, system="", timeout=90, max_tokens=2048):
    """要一段 JSON：容忍 ```json 包裹、前后废话，取第一个平衡的 JSON 片段。"""
    text = _call(connection, prompt, system=system, timeout=timeout, max_tokens=max_tokens)
    return _extract_json(text)


def _extract_json(text: str):
    cleaned = re.sub(r"```(?:json)?", "", str(text)).strip()
    start = min((index for index in (cleaned.find("{"), cleaned.find("[")) if index >= 0), default=-1)
    if start < 0:
        raise LlmError(f"回包里没有 JSON：{cleaned[:120]}")
    depth = 0
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                snippet = cleaned[start:index + 1]
                try:
                    return json.loads(snippet)
                except ValueError as error:
                    raise LlmError(f"JSON 解析失败：{error}｜{snippet[:120]}") from None
    raise LlmError(f"JSON 不完整：{cleaned[start:start + 120]}")
