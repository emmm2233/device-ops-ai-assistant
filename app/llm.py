"""DeepSeek 官方 API 的最小客户端（只用标准库，无第三方依赖）。

Key 来源（按顺序）：
1. 环境变量 DEEPSEEK_API_KEY
2. 环境变量 DEEPSEEK_KEY_FILE 指向的文件

安全约定：**任何日志/异常/回显都不得包含 key**。本模块只返回状态码与错误摘要。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    pass


def _load_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if key:
        return key
    key_file = os.environ.get("DEEPSEEK_KEY_FILE", "").strip()
    if not key_file:
        raise LLMError("找不到 key：请设环境变量 DEEPSEEK_API_KEY，或 DEEPSEEK_KEY_FILE 指向 key 文件")
    path = Path(key_file)
    if not path.exists():
        raise LLMError(f"找不到 key 文件：{path}")
    raw = path.read_text(encoding="utf-8-sig", errors="ignore")
    key = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    if not key.startswith("sk-"):
        raise LLMError("key 文件内容不像 DeepSeek key（应以 sk- 开头）")
    return key


def chat(messages: list[dict], tools: list[dict] | None = None, *,
         model: str = MODEL, temperature: float = 0.0, max_tokens: int = 1024,
         timeout: int = 60, retries: int = 2) -> dict:
    """返回 OpenAI 兼容的响应 dict：{"choices": [...], "usage": {...}}。"""
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(API_URL, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {_load_key()}")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")[:300]
            last_err = f"HTTP {e.code}: {detail}"
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise LLMError(last_err) from None
        except urllib.error.URLError as e:
            last_err = f"网络错误: {e.reason}"
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise LLMError(last_err) from None
    raise LLMError(last_err or "未知错误")


def usage_of(resp: dict) -> dict:
    u = resp.get("usage") or {}
    return {
        "prompt_tokens": int(u.get("prompt_tokens", 0)),
        "completion_tokens": int(u.get("completion_tokens", 0)),
        "total_tokens": int(u.get("total_tokens", 0)),
        # DeepSeek 定价（2026 口径，元/百万 token）：输入 2 / 输出 8，缓存命中更便宜；此处按上界估
        "cost_cny": round(u.get("prompt_tokens", 0) / 1e6 * 2 + u.get("completion_tokens", 0) / 1e6 * 8, 6),
    }
