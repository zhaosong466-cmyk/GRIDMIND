"""Optional gamepad / UDP-action PTT bindings.

``GAMEPAD_BUTTONS`` keeps the legacy XInput poll masks. The live application reads
the F1 25 UDP ``BUTN`` event instead, whose button flags use a completely different
bit layout (``TELEMETRY_BUTTON_BITS`` below), plus the twelve in-game UDP Actions.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from typing import Any, Callable

GAMEPAD_BUTTONS: dict[str, tuple[int, str]] = {
    "A": (0x1000, "✕ / Cross / A"), "B": (0x2000, "○ / Circle / B"), "X": (0x4000, "□ / Square / X"), "Y": (0x8000, "△ / Triangle / Y"),
    "LB": (0x0100, "L1 / LB 左肩键"), "RB": (0x0200, "R1 / RB 右肩键"),
    "LT": (-1, "L2 / LT 左扳机"), "RT": (-2, "R2 / RT 右扳机"),
    "Back": (0x0020, "Create / Share / Back"), "Start": (0x0010, "Options / Start"),
    "LS": (0x0040, "L3 / 左摇杆按下"), "RS": (0x0080, "R3 / 右摇杆按下"),
    "DPadUp": (0x0001, "方向键上"), "DPadDown": (0x0002, "方向键下"),
    "DPadLeft": (0x0004, "方向键左"), "DPadRight": (0x0008, "方向键右"),
}

# F1 25 UDP Event "BUTN" m_eventDetails.buttonStatus bit flags, from the official
# "Data Output from F1 25" specification (Appendices → Button flags).
# NOTE: these are NOT XInput wButtons masks. Face buttons occupy bits 0-3 and
# D-pad bits 4-7; e.g. Square/X is 0x8 and D-pad Down is 0x80.
TELEMETRY_BUTTON_BITS: dict[str, int] = {
    "A": 0x00000001, "Y": 0x00000002, "B": 0x00000004, "X": 0x00000008,
    "DPadLeft": 0x00000010, "DPadRight": 0x00000020, "DPadUp": 0x00000040, "DPadDown": 0x00000080,
    "Start": 0x00000100, "LB": 0x00000200, "RB": 0x00000400, "LT": 0x00000800, "RT": 0x00001000,
    "LS": 0x00002000, "RS": 0x00004000,
}
# In-game Controls → UDP Action 1-12. These bits are set only when the game
# action itself is bound and pressed, so they are the safe choice for controller
# PTT: unrelated physical presses (menus, radio, camera...) do not raise them.
UDP_ACTION_BUTTONS: dict[str, tuple[int, str]] = {
    f"UDP{n}": (1 << (19 + n), f"UDP Action {n}（游戏内 UDP 按键）") for n in range(1, 13)
}
_ALIASES = {
    "": "", "none": "", "off": "", "无": "", "不绑定": "",
    "cross": "A", "a键": "A", "circle": "B", "b键": "B", "square": "X", "x键": "X", "triangle": "Y", "y键": "Y",
    "leftshoulder": "LB", "lb键": "LB", "leftbumper": "LB", "rightshoulder": "RB", "rb键": "RB", "rightbumper": "RB",
    "lefttrigger": "LT", "lt键": "LT", "righttrigger": "RT", "rt键": "RT",
    "back": "Back", "view": "Back", "select": "Back", "start": "Start", "menu": "Start",
    "leftstick": "LS", "l3": "LS", "rightstick": "RS", "r3": "RS",
    "up": "DPadUp", "dpadup": "DPadUp", "方向键上": "DPadUp",
    "down": "DPadDown", "dpaddown": "DPadDown", "方向键下": "DPadDown",
    "left": "DPadLeft", "dpadleft": "DPadLeft", "方向键左": "DPadLeft",
    "right": "DPadRight", "dpadright": "DPadRight", "方向键右": "DPadRight",
}
for _name in GAMEPAD_BUTTONS:
    _ALIASES[_name.lower()] = _name
for _name in UDP_ACTION_BUTTONS:
    _num = _name[3:]
    for _alias in (_name.lower(), f"udp{_num}", f"udp_action_{_num}", f"udp_action{_num}", f"udpaction{_num}", f"udp-{_num}", f"udp按键{_num}", f"udp 按键 {_num}", f"udp 动作 {_num}"):
        _ALIASES[_alias] = _name

TRIGGER_THRESHOLD = 80


def normalize_gamepad_button(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    low = text.lower()
    if low in _ALIASES:
        return _ALIASES[low]
    return ""


def gamepad_button_label(name: Any) -> str:
    canon = normalize_gamepad_button(name)
    if not canon:
        return "未绑定"
    if canon in UDP_ACTION_BUTTONS:
        return UDP_ACTION_BUTTONS[canon][1]
    return GAMEPAD_BUTTONS[canon][1]


def is_gamepad_button_pressed(button: Any, wbuttons: int, left_trigger: int = 0, right_trigger: int = 0) -> bool:
    canon = normalize_gamepad_button(button)
    if not canon:
        return False
    mask, _ = GAMEPAD_BUTTONS[canon]
    if mask == -1:
        return int(left_trigger) >= TRIGGER_THRESHOLD
    if mask == -2:
        return int(right_trigger) >= TRIGGER_THRESHOLD
    return bool(int(wbuttons) & mask)


def telemetry_button_pressed(button: Any, mask: int) -> bool:
    """Whether the configured physical button / UDP Action is set in BUTN buttonStatus."""
    canon = normalize_gamepad_button(button)
    bit = TELEMETRY_BUTTON_BITS.get(canon)
    if bit is None and canon in UDP_ACTION_BUTTONS:
        bit = UDP_ACTION_BUTTONS[canon][0]
    return bool(bit and (int(mask or 0) & bit))


if os.name == "nt":
    class _XInputGamepad(ctypes.Structure):
        _fields_ = [
            ("wButtons", ctypes.c_ushort), ("bLeftTrigger", ctypes.c_ubyte), ("bRightTrigger", ctypes.c_ubyte),
            ("sThumbLX", ctypes.c_short), ("sThumbLY", ctypes.c_short),
            ("sThumbRX", ctypes.c_short), ("sThumbRY", ctypes.c_short),
        ]

    class _XInputState(ctypes.Structure):
        _fields_ = [("dwPacketNumber", ctypes.c_ulong), ("Gamepad", _XInputGamepad)]
else:
    _XInputGamepad = _XInputState = None  # type: ignore[assignment]


def _load_xinput() -> Any:
    if os.name != "nt":
        return None
    for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(dll)
            fn = lib.XInputGetState
            fn.argtypes = [ctypes.c_uint32, ctypes.POINTER(_XInputState)]
            fn.restype = ctypes.c_uint32
            return fn
        except Exception:
            continue
    return None


class XInputGamepadPoller:
    """Polls all four XInput slots. Callbacks fire only on pressed transitions."""
    def __init__(self, binding_provider: Callable[[], str], on_press: Callable[[], Any], on_release: Callable[[], Any], interval: float = 0.018) -> None:
        self.binding_provider = binding_provider
        self.on_press, self.on_release = on_press, on_release
        self.interval = interval
        self._get_state = _load_xinput()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pressed = False
        self._connected = False
        self._active_button = ""
        self._last_state: _XInputState | None = None
        self._state_lock = threading.RLock()

    def start(self) -> None:
        if self._get_state is None or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gm-gamepad", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=0.5)

    def _poll_raw(self) -> tuple[bool, int, int, int]:
        if self._get_state is None or _XInputState is None:
            return False, 0, 0, 0
        state = _XInputState()
        for slot in range(4):
            try:
                if self._get_state(slot, ctypes.byref(state)) == 0:
                    g = state.Gamepad
                    self._last_state = state
                    return True, int(g.wButtons), int(g.bLeftTrigger), int(g.bRightTrigger)
            except Exception:
                continue
        return False, 0, 0, 0

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                connected, buttons, lt, rt = self._poll_raw()
                button = normalize_gamepad_button(self.binding_provider())
                with self._state_lock:
                    self._connected = connected
                    self._active_button = button
                pressed = bool(button) and is_gamepad_button_pressed(button, buttons, lt, rt) if connected else False
                if pressed != self._pressed:
                    self._pressed = pressed
                    try:
                        (self.on_press if pressed else self.on_release)()
                    except Exception:
                        pass
            except Exception:
                pass
            self._stop.wait(self.interval)

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            button = self._active_button
            if not button:
                button = normalize_gamepad_button(self.binding_provider())
            return {
                "available": self._get_state is not None,
                "connected": bool(self._connected),
                "binding": button,
                "binding_label": gamepad_button_label(button),
                "pressed": bool(self._pressed),
            }
