"""Workspace-local configuration and paths for GRIDMIND.

Everything the app writes (settings, WAV cache, logs, models) stays inside the
project directory. No machine-wide installation or registry access is needed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from .ai.prompt import DEFAULT_SYSTEM_PROMPT
from .vision_prompts import PROMPT_DEFAULTS

LOG = logging.getLogger("gridmind")

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
CAREERS_DIR = DATA_DIR / "careers"
EVIDENCE_DIR = DATA_DIR / "evidence"
ASSETS_DIR = DATA_DIR / "assets"
CUSTOM_AUDIO_DIR = ASSETS_DIR / "audio"
CUSTOM_BRANDING_DIR = ASSETS_DIR / "branding"
CACHE_DIR = ROOT / ".cache"
LOG_DIR = ROOT / "logs"
STATIC_DIR = ROOT / "pitwall" / "static"
MODELS_DIR = ROOT / "models"
PIPER_DIR = MODELS_DIR / "piper"
WHISPER_DIR = MODELS_DIR / "whisper"
TTS_CACHE_DIR = CACHE_DIR / "tts"
AUDIO_CACHE_DIR = CACHE_DIR / "audio"
CONFIG_PATH = DATA_DIR / "config.json"

for _directory in (DATA_DIR, CAREERS_DIR, EVIDENCE_DIR, ASSETS_DIR, CUSTOM_AUDIO_DIR, CUSTOM_BRANDING_DIR, CACHE_DIR, LOG_DIR, TTS_CACHE_DIR, AUDIO_CACHE_DIR):
    _directory.mkdir(parents=True, exist_ok=True)


DEFAULTS: dict[str, Any] = {
    # Telemetry
    "udp_host": "127.0.0.1",
    "udp_port": 20777,
    "simulation_mode": False,
    # AI API (OpenAI-compatible)
    "llm_base_url": "https://api.deepseek.com",
    "llm_model": "deepseek-flash",
    "llm_api_key": "",
    "llm_temperature": 0.35,
    "llm_max_tokens": 512,
    "llm_timeout_s": 35.0,
    "vision_model": "",
    "thinking_mode": "auto",
    "career_notify_mode": "race_only",
    "prompt_standings": PROMPT_DEFAULTS["prompt_standings"],
    "prompt_performance": PROMPT_DEFAULTS["prompt_performance"],
    "prompt_race_result": PROMPT_DEFAULTS["prompt_race_result"],
    "custom_cues": {},
    "custom_branding": {},
    "proactive_enabled": True,
    "proactive_cooldown_s": 14.0,
    # Manual global kill-switch for all AI / API functions (chat, proactive,
    # vision extraction, style trial, connection test, cloud ASR fallback).
    "ai_paused": False,
    # Independent deterministic qualifying callout switches (AI-controllable
    # only through the strict hidden control protocol).
    "script_qualifying_sectors": True,
    "script_q3_order": True,
    "script_position_drop": True,
    # After saving strategy: a local cue always plays; optional AI confirmation
    # is off by default so saving never spends model tokens unless opted in.
    "strategy_announce_on_save": False,
    # Engineer response intensity & dialogue persona style
    "gear": "standard",
    "dialogue_style": "default",
    # Voice interaction
    "mic_mode": "push_to_talk",
    "ptt_key": "F9",
    "ptt_gamepad_button": "",
    "input_device": None,
    "output_device": None,
    "tts_engine": "piper",
    "tts_voice_profile": "auto",
    "tts_rate": 1.0,
    "tts_volume": 0.9,
    "tts_enabled": True,
    "radio_chime_enabled": True,
    "pause_music_on_mic": True,
    "music_duck_amount": 0.65,
    "radio_chime_volume": 0.72,
    "telemetry_online_cue_enabled": True,
    "asr_model": str(WHISPER_DIR),
    "asr_language": "auto",
    "asr_compute_type": "int8",
    "cloud_asr_enabled": False,
    "cloud_asr_base_url": "",
    "cloud_asr_model": "",
    "cloud_asr_api_key": "",
    # UI
    "overlay_mode": False,
    "always_on_top": False,
    "show_thinking": True,
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
}

SECRET_KEYS = {"llm_api_key", "cloud_asr_api_key"}
MASK = "••••••••"
# Exact SHA-256 of previous built-in defaults whose prompt can be upgraded
# automatically. User-edited prompts (different hashes) are never overwritten.
LEGACY_SYSTEM_PROMPT_HASHES = {
    "4458219680075a38bb206371ca48be12202ee16bf3f589918b2835af4c04e861",  # v1.7.11 default before proactive provenance rules
    "e6f94dc12c78e23073ca1afed0f5c49cf28abe882ab2663346ea6617795c9468",  # pre-fuel-semantics v1.7.6 default
    "e2ab4eb7780d866072df4ef167c5a97903739142442d82f9b3d243105f9764ad",  # v1.1 initial default
    "e201dd2c24ec1e271f81b84cfb9047f0b9d103d02d3e196a74c93a2d89f88550",  # v1.1.1 defensive-tone interim default
    "90c3d6b61d774380878be669e4e85c4bd19f73b709b8ed33b90a53ad57affa1c",  # v1.1.2 mode-aware interim default
    "6a470fe27e0f55b5e266fd7b82317c1807a244a70ada951666a24f1f716072ba",  # v1.1.3 hidden internal-rules interim default
}

# Exact SHA-256 of the untouched provisional v1.0.0 vision presets replaced by
# the real-reference calibration (race/sprint standings matrix + R&D progress
# history). Only exact built-in matches migrate; user-edited prompts stay.
LEGACY_VISION_PROMPT_HASHES: dict[str, set[str]] = {
    "prompt_standings": {"c15360e46fb7dcfd6e163f84aa05ae6f10335ed94fd99bf08140b02e2d90ef76"},
    "prompt_performance": {"878002dc18a4dcf782cd860c1821d0910af7c12074a641c594055ef2e73b06e4"},
}

GEAR_CONFIG: dict[str, dict[str, Any]] = {
    "concise": {
        "label": "精简",
        "english": "CONCISE",
        "max_tokens": 120,
        "target_chars": "35–75 个汉字，通常 1–2 句",
        "tone_rule": "只讲结论和最关键的 1 个数字/动作；不做扩展分析。",
        "cooldown_s": 30.0,
        "max_proactive_per_min": 2,
        "instructions": "保持极简；直接结论；必要时才补充一句依据。",
    },
    "standard": {
        "label": "标准",
        "english": "STANDARD",
        "max_tokens": 280,
        "target_chars": "60–170 个汉字，通常 2–4 句",
        "tone_rule": "结论先行，加最关键的依据或一条可执行建议。",
        "cooldown_s": 15.0,
        "max_proactive_per_min": 4,
        "instructions": "保持均衡；给结论 + 关键依据；必要时给一个备选及触发条件。",
    },
    "detailed": {
        "label": "详尽",
        "english": "DEEP DIVE",
        "max_tokens": 560,
        "target_chars": "120–320 个汉字，通常 4–8 句",
        "tone_rule": "给出完整判断：结论、数据依据、风险、备选与触发条件，但不要啰嗦复述全部遥测。",
        "cooldown_s": 8.0,
        "max_proactive_per_min": 7,
        "instructions": "深入分析；解释趋势和取舍；给出条件式备选，同时保持口语与可执行性。",
    },
}

_LOCK = threading.RLock()


def _coerce(key: str, value: Any) -> Any:
    default = DEFAULTS.get(key)
    if key in {"llm_api_key", "cloud_asr_api_key"}:
        return "" if value is None else str(value).strip()
    if key == "system_prompt":
        text = str(value or "").strip()
        return text if text else DEFAULT_SYSTEM_PROMPT
    if key in PROMPT_DEFAULTS:
        text = str(value or "").strip()
        return text[:16000] if text else PROMPT_DEFAULTS[key]
    if key in {"custom_cues", "custom_branding"}:
        return copy.deepcopy(value) if isinstance(value, dict) else {}
    if key in {"input_device", "output_device"}:
        if value in ("", None, "default", "None"):
            return None
    if key == "ptt_gamepad_button":
        from .gamepad import normalize_gamepad_button
        return normalize_gamepad_button(value)
    if key in {"udp_port"}:
        try:
            return max(1, min(65535, int(value)))
        except (TypeError, ValueError):
            return default
    if key in {"llm_temperature"}:
        try:
            return max(0.0, min(2.0, float(value)))
        except (TypeError, ValueError):
            return default
    if key in {"llm_max_tokens"}:
        try:
            return max(64, min(2048, int(value)))
        except (TypeError, ValueError):
            return default
    if key in {"llm_timeout_s"}:
        try:
            return max(5.0, min(120.0, float(value)))
        except (TypeError, ValueError):
            return default
    if key in {"tts_rate"}:
        try:
            return max(0.6, min(1.8, float(value)))
        except (TypeError, ValueError):
            return default
    if key in {"tts_volume", "radio_chime_volume", "music_duck_amount"}:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return default
    if key in {"proactive_cooldown_s"}:
        try:
            return max(3.0, min(120.0, float(value)))
        except (TypeError, ValueError):
            return default
    if isinstance(default, bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        try:
            return type(default)(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, str):
        text = "" if value is None else str(value).strip()
        if key == "gear" and text not in GEAR_CONFIG:
            return "standard"
        if key == "dialogue_style":
            from .styles import normalize_style_id
            return normalize_style_id(text)
        if key == "mic_mode" and text not in {"push_to_talk", "always_on"}:
            return "push_to_talk"
        if key == "career_notify_mode" and text not in {"race_only", "race_and_sprint"}:
            return "race_only"
        if key == "thinking_mode":
            from .ai.client import normalize_thinking_mode
            return normalize_thinking_mode(text)
        if key == "tts_voice_profile" and text not in {"auto", "gp_baritone", "male_clear", "female_default", "marcus_warm", "bono_warm", "adami_steady", "bozzi_clear", "santi_steady", "will_bright", "tom_calm"}:
            return "auto"
        if key in {"udp_host", "llm_base_url", "llm_model"} and not text:
            return default
        return text[:240]
    return value


class Config:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = Path(path)
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._saved_data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self._runtime_keys: set[str] = set()
        self.load()

    def set_runtime(self, key: str, value: Any) -> None:
        """Override a setting for this process only (used by preview shortcuts)."""
        if key not in DEFAULTS:
            return
        with _LOCK:
            self._data[key] = _coerce(key, value)
            self._runtime_keys.add(key)

    def load(self) -> None:
        with _LOCK:
            data = copy.deepcopy(DEFAULTS)
            upgraded_prompt = False
            upgraded_vision_prompt = False
            upgraded_asr_language = False
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        for key, value in loaded.items():
                            if key in DEFAULTS:
                                data[key] = _coerce(key, value)
                        old_prompt = str(loaded.get("system_prompt") or "")
                        if old_prompt and hashlib.sha256(old_prompt.encode("utf-8")).hexdigest() in LEGACY_SYSTEM_PROMPT_HASHES:
                            data["system_prompt"] = DEFAULT_SYSTEM_PROMPT
                            upgraded_prompt = True
                        for key, legacy_hashes in LEGACY_VISION_PROMPT_HASHES.items():
                            old_vision = str(loaded.get(key) or "")
                            if old_vision and hashlib.sha256(old_vision.encode("utf-8")).hexdigest() in legacy_hashes:
                                data[key] = PROMPT_DEFAULTS[key]
                                upgraded_vision_prompt = True
                        # Old built-in default forced Whisper to Chinese, which
                        # translated/transliterated English speech. Preserve the
                        # spoken language by auto-detecting once.
                        if str(loaded.get("asr_language") or "").strip().lower() == "zh":
                            data["asr_language"] = "auto"
                            upgraded_asr_language = True
                except (OSError, ValueError) as exc:
                    # Never lose a config to a bad write; keep defaults and report.
                    LOG.warning("Ignored unreadable config %s: %s", self.path.name, exc)
            data["gear"] = _coerce("gear", data.get("gear"))
            data["mic_mode"] = _coerce("mic_mode", data.get("mic_mode"))
            data["ptt_key"] = normalize_key_name(data.get("ptt_key") or "F9")
            self._data = data
            self._saved_data = copy.deepcopy(data)
            self._runtime_keys.clear()
            if upgraded_prompt or upgraded_vision_prompt or upgraded_asr_language:
                # Preserve API keys and every other user setting; only replace
                # untouched legacy built-in prompts with the new defaults.
                self.save()

    def save(self) -> None:
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._saved_data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def get(self, key: str, default: Any = None) -> Any:
        with _LOCK:
            return self._data.get(key, default)

    def as_dict(self) -> dict[str, Any]:
        with _LOCK:
            return copy.deepcopy(self._data)

    def public(self, include_devices: bool = False, devices: dict[str, Any] | None = None) -> dict[str, Any]:
        data = self.as_dict()
        for secret in SECRET_KEYS:
            data[secret] = MASK if data.get(secret) else ""
        if include_devices:
            data["input_devices"] = (devices or {}).get("input", [])
            data["output_devices"] = (devices or {}).get("output", [])
        return data

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("settings patch must be an object")
        changed: dict[str, Any] = {}
        persisted_changed = False
        with _LOCK:
            for key, raw in patch.items():
                if key not in DEFAULTS or key in {"input_devices", "output_devices"}:
                    continue
                if key in SECRET_KEYS and (raw is None or raw == "" or raw == MASK):
                    continue
                if key == "ptt_key":
                    value = normalize_key_name(raw)
                else:
                    value = _coerce(key, raw)
                if self._data.get(key) != value:
                    self._data[key] = value
                    changed[key] = value
                # Explicit user/API updates become persisted settings and end
                # any temporary runtime override for that key.
                if key in self._runtime_keys or self._saved_data.get(key) != value:
                    self._saved_data[key] = copy.deepcopy(value)
                    self._runtime_keys.discard(key)
                    persisted_changed = True
            if changed or persisted_changed:
                self.save()
            return copy.deepcopy(changed)

    def reset_prompt(self) -> str:
        with _LOCK:
            self._data["system_prompt"] = DEFAULT_SYSTEM_PROMPT
            self._saved_data["system_prompt"] = DEFAULT_SYSTEM_PROMPT
            self.save()
            return DEFAULT_SYSTEM_PROMPT

    def clear_secret(self, key: str) -> None:
        if key in SECRET_KEYS:
            with _LOCK:
                self._data[key] = ""
                self._saved_data[key] = ""
                self.save()


def normalize_key_name(raw: Any) -> str:
    """Canonical labels for single global hotkeys (letters, digits, F-keys, named keys)."""
    text = str(raw or "F9").strip()
    if not text:
        return "F9"
    low = text.lower().replace("key.", "")
    named = {
        "space": "Space", "spacebar": "Space", " ": "Space",
        "return": "Enter", "enter": "Enter",
        "esc": "Esc", "escape": "Esc",
        "tab": "Tab", "backspace": "Backspace",
        "insert": "Insert", "delete": "Delete", "del": "Delete",
        "home": "Home", "end": "End", "page_up": "PageUp", "page_down": "PageDown",
        "up": "Up", "down": "Down", "left": "Left", "right": "Right",
        "ctrl": "Ctrl", "ctrl_l": "Ctrl", "ctrl_r": "Ctrl",
        "alt": "Alt", "alt_l": "Alt", "alt_r": "Alt", "alt_gr": "Alt",
        "shift": "Shift", "shift_l": "Shift", "shift_r": "Shift",
        "caps_lock": "CapsLock", "capslock": "CapsLock",
        "num_lock": "NumLock", "scroll_lock": "ScrollLock",
        "pause": "Pause", "print_screen": "PrintScreen",
    }
    if low in named:
        return named[low]
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return f"F{int(low[1:])}"
    if len(text) == 1:
        return text.lower() if text.isalpha() else text
    # Unknown multi-character names are kept but sanitized; hotkey manager maps
    # them to pynput Key.<lower> when available.
    return "".join(ch for ch in text.title() if ch.isalnum())[:24] or "F9"
