from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pitwall.ai.client import (
    LLMSettings,
    MAX_COMPLETION_TOKENS,
    OpenAICompatClient,
    effective_max_tokens,
    normalize_thinking_mode,
    reasoning_token_reserve,
    thinking_payload,
)
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState


@pytest.mark.parametrize("raw,expected", [
    ("auto", "auto"), ("default", "auto"), ("provider_default", "auto"), ("bogus", "auto"), ("", "auto"),
    ("off", "off"), ("disabled", "off"), ("disable", "off"), ("none", "off"),
    ("low", "low"), ("minimal", "low"),
    ("high", "high"), ("medium", "high"), ("xhigh", "high"),
    ("max", "max"), ("ultra", "max"), (None, "auto"),
])
def test_normalize_thinking_mode_aliases(raw, expected) -> None:
    assert normalize_thinking_mode(raw) == expected


def test_thinking_payload_for_deepseek_and_other_providers() -> None:
    for official in ("https://api.deepseek.com", "https://api.deepseek.com/v1", "https://api.deepseek.com/v1/chat/completions", "https://API.DEEPSEEK.COM/v1"):
        assert thinking_payload("auto", official) == {"thinking": {"type": "disabled"}}
    # Other services never receive DeepSeek-only fields in auto mode.
    for other in ("https://api.openai.com/v1", "https://api.deepseek.com.evil.example/v1", "http://127.0.0.1:11434/v1", ""):
        assert thinking_payload("auto", other) == {}
    for mode in ("off", "low", "high", "max"):
        ds = thinking_payload(mode, "https://api.deepseek.com")
        if mode == "off":
            assert ds == {"thinking": {"type": "disabled"}}
        else:
            assert ds == {"thinking": {"type": "enabled"}, "reasoning_effort": mode}
        # An explicit choice can also be used with a DeepSeek-compatible proxy.
        assert thinking_payload(mode, "https://my-compatible-proxy.example/v1") == ds
    assert "reasoning_effort" not in thinking_payload("off", "https://api.deepseek.com")


@pytest.mark.parametrize("mode,base,expect", [
    ("auto", "https://api.deepseek.com", {"thinking": {"type": "disabled"}}),
    ("auto", "https://example.test/v1", {}),
    ("off", "https://example.test/v1", {"thinking": {"type": "disabled"}}),
    ("low", "https://api.deepseek.com/v1", {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}),
    ("high", "https://api.deepseek.com/v1", {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}),
    ("max", "https://example.test/v1", {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}),
])
def test_chat_client_stream_and_complete_payloads_include_thinking(mode: str, base: str, expect: dict) -> None:
    client = OpenAICompatClient(LLMSettings(base, "deepseek-flash", "sk-test", thinking_mode=mode))
    messages = [{"role": "user", "content": "hi"}]
    for stream in (True, False):
        payload = client._payload(messages, stream=stream, max_tokens=64)  # noqa: SLF001
        for key, value in expect.items():
            assert payload[key] == value
        if not expect:
            assert "thinking" not in payload and "reasoning_effort" not in payload
        assert payload["max_tokens"] == effective_max_tokens(64, mode, base)
        if expect.get("thinking", {}).get("type") == "enabled":
            assert payload["max_tokens"] > 64  # reasoning headroom added on top of visible budget
        else:
            assert payload["max_tokens"] == 64
        assert payload["model"] == "deepseek-flash" and payload["stream"] is stream
    assert client._headers()["Authorization"] == "Bearer sk-test"


def test_config_persists_validates_and_injects_thinking_mode(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    assert cfg.get("thinking_mode") == "auto"
    cfg.update({"thinking_mode": "low"})
    assert Config(tmp_path / "config.json").get("thinking_mode") == "low"
    cfg.update({"thinking_mode": "disabled"})
    assert cfg.get("thinking_mode") == "off"
    cfg.update({"thinking_mode": "nonsense"})
    assert cfg.get("thinking_mode") == "auto"
    cfg.update({"thinking_mode": "max", "llm_base_url": "https://api.deepseek.com", "llm_model": "deepseek-flash"})
    public = cfg.public()
    assert public["thinking_mode"] == "max"
    service = EngineerService(cfg, RaceState(), mock=True)
    assert service._llm_settings().thinking_mode == "max"  # noqa: SLF001
    assert service._llm_settings().model == "deepseek-flash"  # noqa: SLF001
    # Defaults for a fresh install should use the fast auto policy.
    fresh = Config(tmp_path / "fresh.json")
    assert fresh.get("thinking_mode") == "auto"


def test_reasoning_reserve_and_effective_budget() -> None:
    assert reasoning_token_reserve("auto", "https://api.deepseek.com") == 0  # official auto = fast/no thinking
    assert reasoning_token_reserve("auto", "https://gateway.example/v1") == 0
    assert reasoning_token_reserve("off", "https://api.deepseek.com") == 0
    assert reasoning_token_reserve("low", "https://api.deepseek.com") == 512
    assert reasoning_token_reserve("high", "https://api.deepseek.com") == 1024
    assert reasoning_token_reserve("max", "https://gateway.example/v1") == 2048
    # Concise 120-token cap no longer starves hidden reasoning in enabled modes.
    assert effective_max_tokens(120, "low", "https://api.deepseek.com") == 632
    assert effective_max_tokens(120, "high", "https://api.deepseek.com") == 1144
    assert effective_max_tokens(120, "max", "https://api.deepseek.com") == 2168
    assert effective_max_tokens(120, "auto", "https://api.deepseek.com") == 120
    assert effective_max_tokens(8000, "max", "https://api.deepseek.com") == MAX_COMPLETION_TOKENS


def test_thinking_request_gets_headroom_even_in_concise_gear(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("gear", "concise")
    cfg.set_runtime("llm_base_url", "https://api.deepseek.com")
    cfg.set_runtime("thinking_mode", "high")
    svc = EngineerService(cfg, RaceState(), mock=False)
    settings = svc._llm_settings()  # noqa: SLF001
    visible = min(settings.max_tokens, 120)
    client = OpenAICompatClient(settings)
    payload = client._payload([{"role": "user", "content": "hi"}], stream=True, max_tokens=visible)  # noqa: SLF001
    assert payload["max_tokens"] == 120 + 1024 and payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "high"


def test_empty_visible_answer_explains_reasoning_budget_and_reports_sent_tokens(tmp_path: Path, monkeypatch) -> None:
    import pitwall.service as service_module

    class EmptyVisibleClient:
        def __init__(self, settings):
            self.settings = settings
        async def stream(self, messages, *, max_tokens=None, temperature=None):
            sent.append({"visible": max_tokens, "payload_max": OpenAICompatClient(self.settings)._payload(messages, stream=True, max_tokens=max_tokens)["max_tokens"]})  # noqa: SLF001
            if False:
                yield ""

    sent: list[dict] = []
    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("gear", "concise")
        cfg.set_runtime("mock", False)
        cfg.set_runtime("llm_base_url", "https://api.deepseek.com")
        cfg.set_runtime("llm_model", "deepseek-flash")
        cfg.set_runtime("llm_api_key", "sk-test-thinking")
        cfg.set_runtime("thinking_mode", "low")
        cfg.set_runtime("tts_enabled", False)
        cfg.set_runtime("proactive_enabled", False)
        svc = EngineerService(cfg, RaceState(), mock=False)
        await svc.start()
        try:
            await svc.submit_text("现在怎么办？", source="text")
            for _ in range(100):
                if svc._current_task is None:  # noqa: SLF001
                    break
                await asyncio.sleep(0.01)
            msg = svc.messages[-1]
            assert msg["meta"]["empty_visible"] is True
            assert msg["meta"]["reasoning_reserve"] == 512 and msg["meta"]["max_tokens_sent"] == 120 + 512
            assert "推理内容可能占满了输出预算" in msg["text"] and "降低思考档位" in msg["text"]
            assert sent == [{"visible": 120, "payload_max": 632}]
        finally:
            await svc.shutdown()
    monkeypatch.setattr(service_module, "OpenAICompatClient", EmptyVisibleClient)
    asyncio.run(run())
