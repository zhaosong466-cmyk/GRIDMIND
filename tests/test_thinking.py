from __future__ import annotations

from pathlib import Path

import pytest

from pitwall.ai.client import LLMSettings, OpenAICompatClient, normalize_thinking_mode, thinking_payload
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
