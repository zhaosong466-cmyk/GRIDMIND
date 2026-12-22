"""A small, provider-agnostic OpenAI-compatible streaming chat client.

Only two public methods matter to the rest of GRIDMIND:
  * stream(messages, ...) -> async iterator of text deltas
  * complete(messages, ...) -> full text (used by connection tests)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx


class LLMError(RuntimeError):
    """A human-readable LLM failure safe to show in the UI."""


@dataclass
class LLMSettings:
    base_url: str
    model: str
    api_key: str
    temperature: float = 0.35
    max_tokens: int = 300
    timeout_s: float = 35.0
    thinking_mode: str = "auto"


THINKING_MODE_LABELS = {
    "auto": "自动（DeepSeek 官方关闭思考；其他接口不传）",
    "off": "关闭思考",
    "low": "低档思考",
    "high": "高档思考",
    "max": "最高档思考",
}

# Reasoning-capable OpenAI-compatible models often count hidden reasoning
# tokens inside max_tokens. Reserve headroom on top of the requested visible
# answer budget; never let concise=120 starve a thinking response.
REASONING_TOKEN_RESERVE = {"low": 512, "high": 1024, "max": 2048}
MAX_COMPLETION_TOKENS = 8192


def normalize_thinking_mode(value: Any) -> str:
    text = str(value or "auto").strip().lower()
    aliases = {
        "default": "auto", "provider_default": "auto", "auto": "auto",
        "off": "off", "disabled": "off", "disable": "off", "none": "off",
        "low": "low", "minimal": "low", "medium": "high", "high": "high",
        "xhigh": "high", "max": "max", "ultra": "max",
    }
    return aliases.get(text, "auto")


def thinking_payload(mode: Any, base_url: str) -> dict[str, Any]:
    """DeepSeek's thinking controls, kept opt-in for other API providers.

    * auto: only official DeepSeek hosts get an explicit fast default
      (thinking disabled); every other service receives no extra field.
    * off: explicitly disable thinking.
    * low / high / max: enable thinking with that reasoning effort.
    """
    normalized = normalize_thinking_mode(mode)
    if normalized == "auto":
        host = (urlparse(str(base_url or "")).hostname or "").lower().rstrip(".")
        if host != "deepseek.com" and not host.endswith(".deepseek.com"):
            return {}
        return {"thinking": {"type": "disabled"}}
    if normalized == "off":
        return {"thinking": {"type": "disabled"}}
    if normalized in {"low", "high", "max"}:
        return {"thinking": {"type": "enabled"}, "reasoning_effort": normalized}
    return {}


def reasoning_token_reserve(mode: Any, base_url: str) -> int:
    """Extra completion tokens reserved when thinking is actually enabled."""
    payload = thinking_payload(mode, base_url)
    if not isinstance(payload.get("thinking"), dict) or payload["thinking"].get("type") != "enabled":
        return 0
    normalized = normalize_thinking_mode(mode)
    return int(REASONING_TOKEN_RESERVE.get(normalized, 1024))


def effective_max_tokens(requested_visible: int, mode: Any, base_url: str) -> int:
    """Visible answer budget + reasoning headroom, bounded for provider safety."""
    try:
        visible = max(1, int(requested_visible))
    except (TypeError, ValueError):
        visible = 300
    return min(MAX_COMPLETION_TOKENS, visible + reasoning_token_reserve(mode, base_url))


_STATUS_HINTS = {
    400: "请求格式不被接口接受",
    401: "API Key 无效或未通过认证",
    402: "账户余额不足",
    403: "无权访问该模型或接口",
    404: "接口地址或模型名不存在",
    408: "服务端请求超时",
    413: "请求内容过长",
    429: "请求过于频繁或额度受限",
    500: "模型服务内部错误",
    502: "模型服务网关错误",
    503: "模型服务暂时不可用",
    504: "模型服务响应超时",
}


def chat_endpoint(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise LLMError("尚未填写 Base URL")
    if not url.lower().startswith(("http://", "https://")):
        raise LLMError("Base URL 需要以 http:// 或 https:// 开头")
    if url.endswith("/chat/completions"):
        return url
    return url + "/chat/completions"


def _trust_env_for(endpoint: str) -> bool:
    """Keep loopback calls off any system HTTP proxy; remote APIs may still use it."""
    host = (urlparse(str(endpoint or "")).hostname or "").lower()
    return not (host in {"localhost", "::1"} or host.startswith("127."))


def _extract_error(exc: Exception) -> LLMError:
    if isinstance(exc, LLMError):
        return exc
    if isinstance(exc, httpx.TimeoutException):
        return LLMError("模型接口响应超时，请检查网络或换用更快的模型")
    if isinstance(exc, httpx.ConnectError):
        return LLMError("无法连接模型接口，请检查 Base URL 与网络")
    if isinstance(exc, httpx.HTTPError):
        return LLMError(f"模型接口网络错误：{type(exc).__name__}")
    return LLMError(str(exc) or type(exc).__name__)


def _http_error(status: int, body: str) -> LLMError:
    detail = ""
    try:
        payload = json.loads(body)
        err = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("code") or "")
        elif isinstance(err, str):
            detail = err
        elif isinstance(payload, dict) and payload.get("message"):
            detail = str(payload["message"])
    except (ValueError, TypeError):
        detail = body.strip()
    detail = " ".join(detail.replace("\n", " ").split())[:220]
    hint = _STATUS_HINTS.get(status, f"HTTP {status}")
    return LLMError(f"{hint}（HTTP {status}）" + (f"：{detail}" if detail else ""))


class OpenAICompatClient:
    def __init__(self, settings: LLMSettings):
        self.settings = settings

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        key = (self.settings.api_key or "").strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _payload(self, messages: list[dict[str, str]], *, stream: bool, max_tokens: int | None = None) -> dict[str, Any]:
        visible_budget = int(max_tokens or self.settings.max_tokens)
        payload: dict[str, Any] = {
            "model": self.settings.model.strip(),
            "messages": messages,
            "temperature": float(self.settings.temperature),
            "max_tokens": effective_max_tokens(visible_budget, self.settings.thinking_mode, self.settings.base_url),
            "stream": stream,
        }
        payload.update(thinking_payload(self.settings.thinking_mode, self.settings.base_url))
        return payload

    def _timeout(self) -> httpx.Timeout:
        total = max(5.0, float(self.settings.timeout_s))
        return httpx.Timeout(total, connect=min(10.0, total))

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> AsyncIterator[str]:
        """Yield visible answer deltas. Hidden reasoning_content is never shown."""
        if not self.settings.model.strip():
            raise LLMError("尚未填写模型名称")
        endpoint = chat_endpoint(self.settings.base_url)
        payload = self._payload(messages, stream=True, max_tokens=max_tokens)
        if temperature is not None:
            payload["temperature"] = max(0.0, min(2.0, float(temperature)))
        try:
            async with httpx.AsyncClient(timeout=self._timeout(), follow_redirects=False, trust_env=_trust_env_for(endpoint)) as client:
                async with client.stream("POST", endpoint, headers=self._headers(), json=payload) as response:
                    if response.status_code >= 400:
                        raw = (await response.aread()).decode("utf-8", errors="replace")
                        raise _http_error(response.status_code, raw)
                    content_type = response.headers.get("content-type", "").lower()
                    # A few gateways ignore stream=true and return a normal JSON body.
                    if "application/json" in content_type and "text/event-stream" not in content_type:
                        raw = (await response.aread()).decode("utf-8", errors="replace")
                        try:
                            data = json.loads(raw)
                            text = data["choices"][0]["message"].get("content") or ""
                        except (ValueError, KeyError, IndexError, TypeError) as exc:
                            raise LLMError("模型接口返回了无法解析的 JSON") from exc
                        if text:
                            yield str(text)
                        return
                    async for raw_line in response.aiter_lines():
                        line = raw_line.strip()
                        if not line or line.startswith(":") or line.startswith("event:"):
                            continue
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            data = json.loads(data_str)
                        except ValueError:
                            continue
                        if isinstance(data, dict) and data.get("error"):
                            err = data["error"]
                            msg = err.get("message") if isinstance(err, dict) else str(err)
                            raise LLMError(f"模型流式响应报错：{str(msg)[:200]}")
                        choices = data.get("choices") if isinstance(data, dict) else None
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if isinstance(piece, str) and piece:
                            yield piece
                        elif isinstance(piece, list):
                            for part in piece:
                                if isinstance(part, dict) and isinstance(part.get("text"), str):
                                    yield part["text"]
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001 - all mapped to readable errors
            raise _extract_error(exc) from exc

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> str:
        if not self.settings.model.strip():
            raise LLMError("尚未填写模型名称")
        endpoint = chat_endpoint(self.settings.base_url)
        payload = self._payload(messages, stream=False, max_tokens=max_tokens)
        if temperature is not None:
            payload["temperature"] = max(0.0, min(2.0, float(temperature)))
        headers = self._headers()
        headers["Accept"] = "application/json"
        try:
            async with httpx.AsyncClient(timeout=self._timeout(), follow_redirects=False, trust_env=_trust_env_for(endpoint)) as client:
                response = await client.post(endpoint, headers=headers, json=payload)
                if response.status_code >= 400:
                    raise _http_error(response.status_code, response.text)
                data = response.json()
                message = data["choices"][0]["message"]
                return str(message.get("content") or "").strip()
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _extract_error(exc) from exc


# The small fixed probe asks for the shortest possible visible token so a
# connection test costs a fraction of a cent on low-cost compatible APIs.
CONNECTION_PROBE = [
    {"role": "system", "content": "This is a connectivity test. Reply with exactly: OK"},
    {"role": "user", "content": "ping"},
]
