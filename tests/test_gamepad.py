from __future__ import annotations

from pathlib import Path

from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.gamepad import (
    GAMEPAD_BUTTONS,
    TELEMETRY_BUTTON_BITS,
    UDP_ACTION_BUTTONS,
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
    assert normalize_gamepad_button("udp_action_3") == "UDP3"
    assert normalize_gamepad_button("UDP 按键 12") == "UDP12" and normalize_gamepad_button("udp13") == ""
    assert gamepad_button_label("UDP3") == "UDP Action 3（游戏内 UDP 按键）"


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
    # Official F1 25 BUTN.buttonStatus flags (NOT XInput wButtons masks):
    # Cross/Triangle/Circle/Square, D-pad, Options, L1/R1, L2/R2, stick clicks.
    assert TELEMETRY_BUTTON_BITS == {
        "A": 0x1, "Y": 0x2, "B": 0x4, "X": 0x8,
        "DPadLeft": 0x10, "DPadRight": 0x20, "DPadUp": 0x40, "DPadDown": 0x80,
        "Start": 0x100, "LB": 0x200, "RB": 0x400, "LT": 0x800, "RT": 0x1000,
        "LS": 0x2000, "RS": 0x4000,
    }
    for name, bit in TELEMETRY_BUTTON_BITS.items():
        assert telemetry_button_pressed(name, bit) is True
        assert telemetry_button_pressed(name, 0) is False
        assert telemetry_button_pressed(name, bit | 0x80000000) is True
    # Regression: the old XInput-style table let Square/X (0x8) fire DPadDown,
    # Circle/B (0x4) fire DPadUp, Triangle/Y (0x2) fire DPadRight and Cross/A
    # (0x1) fire DPadLeft. Raw face buttons must never match D-pad bindings.
    for raw_face in (0x1, 0x2, 0x4, 0x8):
        for dpad in ("DPadLeft", "DPadRight", "DPadUp", "DPadDown"):
            assert telemetry_button_pressed(dpad, raw_face) is False
    assert telemetry_button_pressed("DPadDown", 0x80) is True
    assert telemetry_button_pressed("RS", 0x2000) is False  # 0x2000 is Left Stick Click
    assert telemetry_button_pressed("RS", 0x4000) is True
    assert telemetry_button_pressed("A", 0x20) is False
    assert telemetry_button_pressed("", 0xFFFFFFFF) is False
    assert telemetry_button_pressed("bogus", 0xFFFFFFFF) is False


def test_udp_actions_use_their_own_official_bits_and_ignore_raw_buttons() -> None:
    assert len(UDP_ACTION_BUTTONS) == 12
    for n in range(1, 13):
        name = f"UDP{n}"
        bit = 1 << (19 + n)
        assert UDP_ACTION_BUTTONS[name][0] == bit
        assert telemetry_button_pressed(name, bit) is True
        assert telemetry_button_pressed(name.lower(), bit) is True
        assert telemetry_button_pressed(name, 0) is False
        # Every other UDP action bit and every raw physical button bit is ignored.
        assert telemetry_button_pressed(name, 0x000FFFFF) is False
        assert telemetry_button_pressed(name, 0xFFFFFFFF ^ bit) is False
    assert UDP_ACTION_BUTTONS["UDP1"][0] == 0x00100000 and UDP_ACTION_BUTTONS["UDP12"][0] == 0x80000000
    assert telemetry_button_pressed("DPadDown", 0x00100000) is False
    assert telemetry_button_pressed("UDP1", 0x80) is False


def test_engine_uses_game_reported_mask_not_xinput_polling(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "engine.json")
    cfg.update({"ptt_gamepad_button": "LB"})
    engine = AudioEngine(cfg)
    events: list[tuple] = []
    engine.ptt_press = lambda source=None: events.append(("press", source))  # type: ignore[method-assign]
    engine.ptt_release = lambda source=None: events.append(("release", source))  # type: ignore[method-assign]
    engine.update_gamepad_mask(0x200)  # L1/LB held (official F1 25 flag)
    engine.update_gamepad_mask(0x200 | 0x1)  # Cross/A also held; PTT stays held
    engine.update_gamepad_mask(0x1)  # L1/LB released
    engine.update_gamepad_mask(0)  # no duplicate release
    assert events == [("press", "gamepad"), ("release", "gamepad")]
    st = engine.status()["gamepad"]
    assert st["available"] is True and st["source"] == "f1_telemetry_button_status"
    assert st["connected"] is True and st["pressed"] is False and st["last_mask"] == 0
    assert st["binding"] == "LB"


def test_unbound_gamepad_ptt_never_triggers_for_any_mask(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "engine.json")
    assert cfg.get("ptt_gamepad_button") == ""
    engine = AudioEngine(cfg)
    events: list[tuple] = []
    engine.ptt_press = lambda source=None: events.append(("press", source))  # type: ignore[method-assign]
    engine.ptt_release = lambda source=None: events.append(("release", source))  # type: ignore[method-assign]
    for mask in (0x1, 0x8, 0x80, 0x200, 0x4000, 0x00100000, 0x80000000, 0xFFFFFFFF, 0):
        engine.update_gamepad_mask(mask)
    assert events == []
    assert engine.status()["gamepad"]["pressed"] is False
    assert engine.status()["ptt_gamepad_button"] == ""


def test_udp_action_binding_only_reacts_to_its_own_bit_and_clears_when_disabled(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "engine.json")
    cfg.update({"ptt_gamepad_button": "udp_action_2"})
    assert cfg.get("ptt_gamepad_button") == "UDP2"
    engine = AudioEngine(cfg)
    events: list[tuple] = []
    engine.ptt_press = lambda source=None: events.append(("press", source))  # type: ignore[method-assign]
    engine.ptt_release = lambda source=None: events.append(("release", source))  # type: ignore[method-assign]
    # Raw gamepad presses (including D-pad, face buttons and stick clicks) do nothing.
    for raw in (0x1, 0x8, 0x80, 0x200, 0x4000, 0x000FFFFF):
        engine.update_gamepad_mask(raw)
    assert events == []
    engine.update_gamepad_mask(0x00200000)  # UDP Action 2 held
    engine.update_gamepad_mask(0x00200000 | 0x8)  # another raw button; stays held
    engine.update_gamepad_mask(0x8)  # UDP Action 2 released
    engine.update_gamepad_mask(0)  # no duplicate release
    assert events == [("press", "gamepad"), ("release", "gamepad")]
    # Disabling the binding while held releases it and blocks later masks.
    engine.update_gamepad_mask(0x00200000)
    assert events[-1] == ("press", "gamepad")
    old = cfg.as_dict()
    changed = cfg.update({"ptt_gamepad_button": ""})
    engine.apply_settings(old, changed)
    assert events[-1] == ("release", "gamepad")
    for mask in (0x00200000, 0xFFFFFFFF, 0):
        engine.update_gamepad_mask(mask)
    assert [e for e in events if e[0] == "press"] == [("press", "gamepad"), ("press", "gamepad")]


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
