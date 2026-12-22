from __future__ import annotations

from pathlib import Path

from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.gamepad import (
    GAMEPAD_BUTTONS,
    TELEMETRY_BUTTON_BITS,
    gamepad_button_label,
    is_gamepad_button_pressed,
    normalize_gamepad_button,
    telemetry_button_pressed,
)
from test_state_service import full_packets, wrap


def test_gamepad_button_aliases_and_labels() -> None:
    assert normalize_gamepad_button("") == "" and normalize_gamepad_button("none") == ""
    assert normalize_gamepad_button("a") == "A" and normalize_gamepad_button("A键") == "A"
    assert normalize_gamepad_button("lb") == "LB" and normalize_gamepad_button("leftBumper") == "LB"
    assert normalize_gamepad_button("RT") == "RT" and normalize_gamepad_button("rightTrigger") == "RT"
    assert normalize_gamepad_button("view") == "Back" and normalize_gamepad_button("menu") == "Start"
    assert normalize_gamepad_button("L3") == "LS" and normalize_gamepad_button("R3") == "RS"
    assert normalize_gamepad_button("dpadup") == "DPadUp" and normalize_gamepad_button("方向键下") == "DPadDown"
    assert normalize_gamepad_button("not-a-button") == ""
    assert gamepad_button_label("LB").startswith("L1") and "LB" in gamepad_button_label("LB")
    assert "Cross" in gamepad_button_label("A") and gamepad_button_label("") == "未绑定"
    assert set(GAMEPAD_BUTTONS) >= {"A", "B", "X", "Y", "LB", "RB", "LT", "RT", "Back", "Start", "LS", "RS", "DPadUp"}


def test_gamepad_button_pressed_transitions_for_bits_and_triggers() -> None:
    for name, (mask, _) in GAMEPAD_BUTTONS.items():
        if mask > 0:
            assert is_gamepad_button_pressed(name, mask) is True
            assert is_gamepad_button_pressed(name, 0) is False
            assert is_gamepad_button_pressed(name, mask ^ 0xFFFF) is False
    assert is_gamepad_button_pressed("LT", 0, left_trigger=80, right_trigger=0) is True
    assert is_gamepad_button_pressed("LT", 0, left_trigger=79) is False
    assert is_gamepad_button_pressed("RT", 0, left_trigger=255, right_trigger=0) is False
    assert is_gamepad_button_pressed("RT", 0, right_trigger=100) is True
    assert is_gamepad_button_pressed("", 0xFFFF, 255, 255) is False
    assert is_gamepad_button_pressed("bogus", 0xFFFF, 255, 255) is False


def test_config_persists_gamepad_binding(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    assert cfg.get("ptt_gamepad_button") == ""
    cfg.update({"ptt_gamepad_button": "leftBumper"})
    assert cfg.get("ptt_gamepad_button") == "LB"
    assert Config(tmp_path / "config.json").get("ptt_gamepad_button") == "LB"
    cfg.update({"ptt_gamepad_button": "invalid"})
    assert cfg.get("ptt_gamepad_button") == ""


def test_keyboard_and_gamepad_ptt_can_coexist(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "engine.json")
    cfg.set_runtime("radio_chime_enabled", False)
    cfg.set_runtime("mic_mode", "push_to_talk")
    engine = AudioEngine(cfg)
    notices: list = []
    engine._dispatch = lambda name, *args: notices.append((name, args))  # type: ignore[method-assign]
    engine._interrupt_tts_for_ptt = lambda: None  # type: ignore[method-assign]
    engine._ensure_input_for_ptt = lambda: None  # type: ignore[method-assign]
    engine._stop_input_stream = lambda: None  # type: ignore[method-assign]
    engine.ptt_press("keyboard")
    assert engine._ptt_active
    # Second source does not restart PTT.
    start = engine._ptt_started_at
    engine.ptt_press("gamepad")
    assert engine._ptt_active and engine._ptt_started_at == start
    engine.ptt_release("keyboard")
    assert engine._ptt_active  # gamepad is still held
    engine.ptt_release("gamepad")
    assert not engine._ptt_active and not engine._ptt_sources
    # Manual (UI button) release clears all held sources.
    engine.ptt_press("gamepad")
    engine.ptt_release()
    assert not engine._ptt_active


def test_f1_telemetry_button_status_bits_for_dualsense_buttons() -> None:
    # Cross / Circle / Square / Triangle, L1/R1, L2/R2, D-pad, Options/Create.
    assert TELEMETRY_BUTTON_BITS == {
        "A": 0x40, "B": 0x20, "X": 0x80, "Y": 0x10, "LB": 0x100, "RB": 0x200,
        "LT": 0x400, "RT": 0x800, "LS": 0x1000, "RS": 0x2000, "Start": 0x4000, "Back": 0x8000,
        "DPadLeft": 0x1, "DPadRight": 0x2, "DPadUp": 0x4, "DPadDown": 0x8,
    }
    for name, bit in TELEMETRY_BUTTON_BITS.items():
        assert telemetry_button_pressed(name, bit) is True
        assert telemetry_button_pressed(name, 0) is False
        assert telemetry_button_pressed(name, bit | 0x1) is True
    assert telemetry_button_pressed("A", 0x20) is False
    assert telemetry_button_pressed("", 0xFFFFFFFF) is False
    assert telemetry_button_pressed("bogus", 0xFFFFFFFF) is False


def test_engine_uses_game_reported_mask_not_xinput_polling(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "engine.json")
    cfg.update({"ptt_gamepad_button": "LB"})
    engine = AudioEngine(cfg)
    events: list[tuple] = []
    engine.ptt_press = lambda source=None: events.append(("press", source))  # type: ignore[method-assign]
    engine.ptt_release = lambda source=None: events.append(("release", source))  # type: ignore[method-assign]
    engine.update_gamepad_mask(0x100)  # L1/LB held
    engine.update_gamepad_mask(0x100 | 0x40)  # another button; PTT stays held
    engine.update_gamepad_mask(0x40)  # L1/LB released
    engine.update_gamepad_mask(0)  # no duplicate release
    assert events == [("press", "gamepad"), ("release", "gamepad")]
    st = engine.status()["gamepad"]
    assert st["available"] is True and st["source"] == "f1_telemetry_button_status"
    assert st["connected"] is True and st["pressed"] is False and st["last_mask"] == 0
    assert st["binding"] == "LB"


def test_buttons_only_event_is_input_signal_not_race_event_or_ai_trigger() -> None:
    from pitwall.telemetry.state import RaceState
    state = RaceState()
    now = 1_700_000_000.0
    for p in full_packets():
        state.apply(p, now)
    before = len(state._recent_events)  # noqa: SLF001
    trig = state.apply(wrap(3, {"event_code": "BUTN", "details": {"buttonStatus": 0x140}}), now + 0.20)
    assert state.button_status == 0x140 and state.button_status_at == now + 0.20
    assert state._recent_events.__len__() == before  # noqa: SLF001
    assert trig == [] and not state.poll_triggers(now + 0.2)
    state.apply(wrap(3, {"event_code": "BUTN", "details": {"buttonStatus": 0}}), now + 0.25)
    assert state.button_status == 0


def test_service_forwards_changed_telemetry_mask_to_audio(tmp_path: Path) -> None:
    from pitwall.service import EngineerService
    from pitwall.telemetry.state import RaceState

    class Audio:
        def __init__(self):
            self.masks: list[int] = []
        def update_gamepad_mask(self, mask: int):
            self.masks.append(mask)
        def play_telemetry_cue(self):
            pass

    svc = EngineerService(Config(tmp_path / "c.json"), RaceState(), audio=Audio(), mock=True)
    svc.consume_parsed_packet(wrap(3, {"event_code": "BUTN", "details": {"buttonStatus": 0x40}}))
    assert svc.audio.masks == [0x40]
    svc.consume_parsed_packet(wrap(3, {"event_code": "BUTN", "details": {"buttonStatus": 0x40}}))
    assert svc.audio.masks == [0x40]  # unchanged mask is not re-sent
    svc.consume_parsed_packet(wrap(3, {"event_code": "BUTN", "details": {"buttonStatus": 0}}))
    assert svc.audio.masks == [0x40, 0]
