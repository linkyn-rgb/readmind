"""阿里云百炼 chat / embedding 客户端。"""
from __future__ import annotations

import json
import logging
import threading
import time

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

_client_lock = threading.Lock()
_client: httpx.Client | None = None
_client_timeout: float | None = None


class AIError(RuntimeError):
    """模型调用或返回格式失败。"""


class AIUnavailable(AIError):
    """未配置 API Key。"""


def is_configured() -> bool:
    """有 Key 才视为可用。"""
    return bool((settings.DASHSCOPE_API_KEY or "").strip())


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {(settings.DASHSCOPE_API_KEY or '').strip()}",
        "Content-Type": "application/json",
    }


def _get_client(timeout: float) -> httpx.Client:
    """复用 Keep-Alive 连接，避免每次模型调用重新握手。"""
    global _client, _client_timeout
    if _client is not None and _client_timeout == timeout and not _client.is_closed:
        return _client
    with _client_lock:
        if _client is None or _client_timeout != timeout or _client.is_closed:
            _client = httpx.Client(timeout=timeout)
            _client_timeout = timeout
        return _client


def _post(path: str, payload: dict) -> dict:
    """发请求；4xx 直接抛出，网络错误按配置重试。"""
    if not is_configured():
        raise AIUnavailable("DASHSCOPE_API_KEY 未配置")

    url = settings.DASHSCOPE_BASE_URL.rstrip("/") + path
    attempts = max(1, int(settings.AI_MAX_RETRIES) + 1)
    last_error: Exception | None = None

    for attempt in range(attempts):
        try:
            client = _get_client(settings.AI_TIMEOUT_SECONDS)
            response = client.post(url, json=payload, headers=_headers())
            if response.status_code >= 400:
                raise AIError(f"DashScope HTTP {response.status_code}: {response.text[:160]}")
            return response.json()
        except AIError:
            raise
        except httpx.HTTPError as exc:
            last_error = exc
            logger.warning(
                "DashScope 请求失败 path=%s attempt=%s/%s: %s",
                path,
                attempt + 1,
                attempts,
                exc,
            )
            if attempt + 1 < attempts:
                time.sleep(0.2)

    raise AIError(f"DashScope 请求失败: {last_error}") from last_error


def _parse_json_object(content: str) -> dict:
    """从模型输出中取 JSON 对象。"""
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise AIError("模型返回不是 JSON 对象")
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AIError("模型返回的 JSON 无法解析") from exc
    if not isinstance(parsed, dict):
        raise AIError("模型返回的 JSON 顶层不是对象")
    return parsed


def chat_json(
    system: str,
    user: str,
    *,
    temperature: float = 0.2,
    max_tokens: int = 1600,
    enable_thinking: bool = False,
    model: str | None = None,
) -> dict:
    """调用 chat 接口并返回 JSON 对象。"""
    data = _post(
        "/chat/completions",
        {
            "model": model or settings.AI_CHAT_MODEL,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "enable_thinking": enable_thinking,
        },
    )
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError("chat 响应缺少 choices[0].message.content") from exc
    return _parse_json_object(content)


def embed_texts(texts: list[str]) -> list[list[float]]:
    """批量取 embedding，单批不超过配置上限。"""
    if not texts:
        return []
    if not is_configured():
        raise AIUnavailable("DASHSCOPE_API_KEY 未配置")

    result: list[list[float]] = []
    batch_size = max(1, int(settings.AI_EMBEDDING_BATCH_SIZE))
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        data = _post(
            "/embeddings",
            {"model": settings.AI_EMBEDDING_MODEL, "input": batch},
        )
        try:
            items = sorted(data["data"], key=lambda item: item.get("index", 0))
        except (KeyError, TypeError) as exc:
            raise AIError("embedding 响应缺少 data") from exc
        if len(items) != len(batch):
            raise AIError("embedding 返回条数与输入不一致")
        for item in items:
            vector = item.get("embedding")
            if not isinstance(vector, list) or not vector:
                raise AIError("embedding 响应缺少向量")
            result.append([float(value) for value in vector])
    return result
