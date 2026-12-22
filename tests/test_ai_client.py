from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web

from pitwall.ai.client import LLMError, LLMSettings, OpenAICompatClient, _trust_env_for, chat_endpoint


def test_chat_endpoint_normalization() -> None:
    assert chat_endpoint("https://example.test/v1/") == "https://example.test/v1/chat/completions"
    assert chat_endpoint("https://example.test/v1/chat/completions") == "https://example.test/v1/chat/completions"
    with pytest.raises(LLMError):
        chat_endpoint("not-a-url")
    with pytest.raises(LLMError):
        chat_endpoint("")


def test_loopback_endpoints_bypass_system_proxy_while_remote_uses_env() -> None:
    assert _trust_env_for("http://127.0.0.1:8765/v1/chat/completions") is False
    assert _trust_env_for("http://127.0.0.2:9000/v1/chat/completions") is False
    assert _trust_env_for("http://localhost:11434/v1/chat/completions") is False
    assert _trust_env_for("http://[::1]:8080/v1/chat/completions") is False
    assert _trust_env_for("https://api.deepseek.com/chat/completions") is True


def test_real_http_streaming_contract_against_local_mock_server() -> None:
    """Exercises the actual httpx SSE parser/gateway path without external cost."""
    captured: list[dict[str, Any]] = []

    async def stream_handler(request: web.Request) -> web.StreamResponse:
        body = await request.json()
        captured.append({"body": body, "auth": request.headers.get("Authorization")})
        if body.get("stream"):
            response = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream; charset=utf-8"})
            await response.prepare(request)
            chunks = ["轮胎", "还够跑", "十二圈。", "先稀混合。"]
            for i, piece in enumerate(chunks):
                payload = {"choices": [{"delta": {"content": piece}, "index": 0}]}
                await response.write(f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8"))
                if i == 1:
                    # Hidden reasoning fields must never leak into the spoken answer.
                    hidden = {"choices": [{"delta": {"reasoning_content": "SECRET_THOUGHT"}, "index": 0}]}
                    await response.write(f"data: {json.dumps(hidden)}\n\n".encode("utf-8"))
                await asyncio.sleep(0.002)
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response
        return web.json_response({"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    async def unauthorized(request: web.Request) -> web.Response:
        return web.json_response({"error": {"message": "bad key"}}, status=401)

    async def slow(request: web.Request) -> web.Response:
        await asyncio.sleep(5)
        return web.json_response({})

    async def run() -> None:
        app = web.Application()
        app.router.add_post("/v1/chat/completions", stream_handler)
        app.router.add_post("/bad/chat/completions", unauthorized)
        app.router.add_post("/slow/chat/completions", slow)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        try:
            settings = LLMSettings(f"http://127.0.0.1:{port}/v1", "mock-fast-model", "sk-local-test", temperature=0.2, max_tokens=123, timeout_s=4)
            client = OpenAICompatClient(settings)
            messages = [{"role": "system", "content": "系统"}, {"role": "user", "content": "燃油够吗？"}]
            parts = [piece async for piece in client.stream(messages)]
            assert "".join(parts) == "轮胎还够跑十二圈。先稀混合。"
            assert "SECRET_THOUGHT" not in "".join(parts)
            req = captured[-1]
            assert req["auth"] == "Bearer sk-local-test"
            assert req["body"]["model"] == "mock-fast-model" and req["body"]["stream"] is True
            assert req["body"]["max_tokens"] == 123 and req["body"]["temperature"] == 0.2
            assert req["body"]["messages"] == messages
            # Non-streaming connection probe path.
            complete = await client.complete([{"role": "user", "content": "ping"}], max_tokens=8)
            assert complete == "OK" and captured[-1]["body"]["stream"] is False
            # Friendly error mapping, no key echoed.
            with pytest.raises(LLMError) as info:
                bad = OpenAICompatClient(LLMSettings(f"http://127.0.0.1:{port}/bad", "m", "sk-never-print"))
                _ = [piece async for piece in bad.stream(messages)]
            assert "401" in str(info.value) and "sk-never-print" not in str(info.value)
            # Timeout path.
            with pytest.raises(LLMError) as timeout_info:
                slow_client = OpenAICompatClient(LLMSettings(f"http://127.0.0.1:{port}/slow", "m", "", timeout_s=5))
                async with __import__("httpx").AsyncClient(timeout=0.15) as fast_fail:
                    # Force a short client timeout by temporarily overriding the method's timeout.
                    orig = slow_client._timeout
                    slow_client._timeout = lambda: __import__("httpx").Timeout(0.15)  # type: ignore[method-assign]
                    try:
                        _ = [piece async for piece in slow_client.stream(messages)]
                    finally:
                        slow_client._timeout = orig  # type: ignore[method-assign]
            assert "超时" in str(timeout_info.value) or "timed out" in str(timeout_info.value).lower()
        finally:
            await runner.cleanup()
    asyncio.run(run())
