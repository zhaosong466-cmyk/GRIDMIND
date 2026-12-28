from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from pitwall import config as cfgmod
from pitwall.config import Config, DEFAULTS, MASK, _coerce


def test_coerce_gamepad_and_clean_unreachable_branch_behavior() -> None:
    assert _coerce("ptt_gamepad_button", "leftBumper") == "LB"
    assert _coerce("ptt_gamepad_button", "R3") == "RS"
    assert _coerce("ptt_gamepad_button", "not-a-button") == ""
    assert _coerce("ptt_gamepad_button", None) == ""
    # Ports/budgets are clamped, bad input falls back to safe default.
    assert _coerce("udp_port", "0") == 1 and _coerce("udp_port", "99999") == 65535
    assert _coerce("udp_port", "bad") == DEFAULTS["udp_port"]
    assert _coerce("llm_max_tokens", 10) == 64 and _coerce("llm_max_tokens", 99999) == 2048
    assert _coerce("thinking_mode", "disabled") == "off" and _coerce("thinking_mode", "nonsense") == "auto"
    assert _coerce("llm_base_url", "") == DEFAULTS["llm_base_url"]
    assert _coerce("mic_mode", "bogus") == "push_to_talk"


def test_config_update_ignores_unknown_masks_secrets_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    cfg = Config(path)
    assert not path.exists()
    changed = cfg.update({
        "gear": "detailed", "llm_api_key": "sk-config-test", "not_a_setting": "ignored",
        "ptt_gamepad_button": "R3", "udp_port": 20778,
    })
    assert changed == {"gear": "detailed", "llm_api_key": "sk-config-test", "ptt_gamepad_button": "RS", "udp_port": 20778}
    reloaded = Config(path)
    assert reloaded.get("gear") == "detailed" and reloaded.get("llm_api_key") == "sk-config-test"
    assert reloaded.get("not_a_setting") is None and reloaded.get("ptt_gamepad_button") == "RS"
    assert reloaded.public()["llm_api_key"] == MASK
    assert "sk-config-test" not in json.dumps(reloaded.public())
    # Mask placeholder/None/empty do not clear a stored real key.
    assert reloaded.update({"llm_api_key": MASK}) == {}
    assert reloaded.update({"llm_api_key": ""}) == {}
    assert reloaded.update({"llm_api_key": None}) == {}
    assert reloaded.get("llm_api_key") == "sk-config-test"


def test_runtime_overrides_are_not_persisted(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.update({"gear": "concise", "llm_api_key": "sk-runtime-test"})
    cfg.set_runtime("gear", "detailed")
    cfg.set_runtime("simulation_mode", True)
    assert cfg.get("gear") == "detailed" and cfg.get("simulation_mode") is True
    cfg.update({"udp_port": 20779})  # saves real settings without runtime override
    fresh = Config(path)
    assert fresh.get("gear") == "concise" and fresh.get("udp_port") == 20779
    assert fresh.get("simulation_mode") is False and fresh.get("llm_api_key") == "sk-runtime-test"


def test_unreadable_config_logs_warning_and_keeps_defaults(tmp_path: Path, caplog) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{ this is not valid json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="gridmind"):
        cfg = Config(path)
    assert cfg.get("gear") == DEFAULTS["gear"] and cfg.get("llm_base_url") == DEFAULTS["llm_base_url"]
    assert any("Ignored unreadable config" in rec.getMessage() for rec in caplog.records)


def test_legacy_default_prompt_is_upgraded_without_touching_key(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    old_prompt = "old built-in default prompt placeholder"
    path.write_text(json.dumps({"system_prompt": old_prompt, "llm_api_key": "sk-keep-test", "gear": "detailed"}), encoding="utf-8")
    # Hash mismatch => custom prompt is left untouched.
    assert Config(path).get("system_prompt") == old_prompt
    # Exact match of a known built-in legacy default upgrades only the prompt, keeping secrets/settings.
    legacy = {hashlib.sha256(old_prompt.encode("utf-8")).hexdigest()}
    monkeypatch.setattr(cfgmod, "LEGACY_SYSTEM_PROMPT_HASHES", legacy)
    upgraded = Config(path)
    assert upgraded.get("system_prompt") == cfgmod.DEFAULT_SYSTEM_PROMPT
    assert upgraded.get("llm_api_key") == "sk-keep-test" and upgraded.get("gear") == "detailed"
    assert Config(path).get("system_prompt") == cfgmod.DEFAULT_SYSTEM_PROMPT


def test_legacy_vision_prompts_migrate_only_exact_defaults_and_keep_edits(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    old_standings = "old provisional standings prompt"
    old_performance = "old provisional performance prompt"
    custom_race = "my custom race sheet prompt"
    path.write_text(json.dumps({
        "prompt_standings": old_standings, "prompt_performance": old_performance,
        "prompt_race_result": custom_race, "llm_api_key": "sk-migrate-test", "thinking_mode": "low",
    }), encoding="utf-8")
    monkeypatch.setattr(cfgmod, "LEGACY_VISION_PROMPT_HASHES", {
        "prompt_standings": {hashlib.sha256(old_standings.encode()).hexdigest()},
        "prompt_performance": {hashlib.sha256(old_performance.encode()).hexdigest()},
    })
    upgraded = Config(path)
    assert upgraded.get("prompt_standings") == cfgmod.PROMPT_DEFAULTS["prompt_standings"]
    assert upgraded.get("prompt_performance") == cfgmod.PROMPT_DEFAULTS["prompt_performance"]
    assert upgraded.get("prompt_race_result") == custom_race  # user-edited prompt never overwritten
    assert upgraded.get("llm_api_key") == "sk-migrate-test" and upgraded.get("thinking_mode") == "low"
    disk = json.loads(path.read_text(encoding="utf-8"))
    assert disk["prompt_standings"] == cfgmod.PROMPT_DEFAULTS["prompt_standings"]
    assert disk["prompt_race_result"] == custom_race and disk["llm_api_key"] == "sk-migrate-test"
    # Customised standings prompt is not replaced when it no longer matches a known legacy hash.
    custom_standings = "my edited standings prompt"
    path.write_text(json.dumps({"prompt_standings": custom_standings}), encoding="utf-8")
    assert Config(path).get("prompt_standings") == custom_standings


def test_existing_instance_probe_only_accepts_gridmind_http_api(monkeypatch) -> None:
    from pitwall import main as main_mod

    class FakeResponse:
        def __init__(self, status, payload):
            self.status = status
            self._body = payload
        def read(self, n=-1):
            return self._body

    class FakeConn:
        reply = (200, b'{"app":{"name":"GRIDMIND"}}')
        raise_error = False
        calls = []
        def __init__(self, host, port, timeout=None):
            self.calls.append((host, port, timeout))
        def request(self, method, path, headers=None):
            self.calls.append((method, path))
        def getresponse(self):
            if self.raise_error:
                raise OSError("refused")
            return FakeResponse(*self.reply)
        def close(self):
            pass

    FakeConn.raise_error = False
    FakeConn.reply = (200, b'{"app":{"name":"GRIDMIND"}}')
    monkeypatch.setattr(main_mod.http.client, "HTTPConnection", FakeConn)
    assert main_mod._existing_gridmind_url("127.0.0.1", 8765) == "http://127.0.0.1:8765/"
    assert main_mod._existing_gridmind_url("0.0.0.0", 8765) == "http://127.0.0.1:8765/"
    assert main_mod._existing_gridmind_url("127.0.0.1", 0) is None
    FakeConn.reply = (200, b'{"app":{"name":"OTHER_APP"}}')
    assert main_mod._existing_gridmind_url("127.0.0.1", 8765) is None
    FakeConn.reply = (502, b"bad gateway")
    assert main_mod._existing_gridmind_url("127.0.0.1", 8765) is None
    FakeConn.raise_error = True
    assert main_mod._existing_gridmind_url("127.0.0.1", 8765) is None
