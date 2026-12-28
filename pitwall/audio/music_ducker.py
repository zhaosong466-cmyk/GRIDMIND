"""Pause external system media while the GRIDMIND microphone is open.

Uses the Windows Global System Media Transport Controls (GSMTC) session
manager instead of blindly toggling the media key: only sessions that are
actually PLAYING at microphone-open time are paused, and only those sessions
are resumed (if still paused) when the microphone closes. Already-paused music
is never accidentally started, and music the user resumed manually during a
long hold is not toggled back off.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import queue
import threading
import time
from typing import Any

LOG = logging.getLogger("gridmind")

try:  # Windows 10/11 WinRT projection (optional: feature degrades to no-op)
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as _SessionManager,
    )
    _WINRT_ERROR = ""
except Exception as exc:  # pragma: no cover - import availability depends on host
    _SessionManager = None  # type: ignore[assignment]
    _WINRT_ERROR = f"{type(exc).__name__}: {exc}"

_PLAYING = 4
_PAUSED = 5

try:  # Windows Core Audio per-session master volume (optional)
    import comtypes as _comtypes
    from pycaw.pycaw import AudioUtilities as _AudioUtilities
    _VOLUME_ERROR = ""
except Exception as exc:  # pragma: no cover
    _comtypes = None  # type: ignore[assignment]
    _AudioUtilities = None  # type: ignore[assignment]
    _VOLUME_ERROR = f"{type(exc).__name__}: {exc}"

# Keep game / Steam / OS UI sounds out of speech ducking. Everything else
# with an audio session (Spotify, Folia, browser media, players, etc.) is
# treated as external background audio and scaled relative to its own volume.
_PROTECTED_PROCESSES = {
    "f1_25.exe", "f1_24.exe", "f1_26.exe", "steam.exe", "steamwebhelper.exe",
    "amdrsserv.exe", "devicedriver.exe", "svchost.exe", "audiodg.exe",
    "explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe",
    "shellexperiencehost.exe", "systemsettings.exe", "textinputhost.exe",
    "applicationframehost.exe", "secure system", "registry", "system",
}


class SystemMusicController:
    """Serialized background controller for system media pause/resume."""

    def __init__(self) -> None:
        self._queue: queue.Queue[str] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._paused: list[tuple[str, Any]] = []
        self._last_action = "idle"
        self._last_error: str | None = None
        self._last_at: float | None = None

    @property
    def available(self) -> bool:
        return _SessionManager is not None

    def start(self) -> None:
        if not self.available:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="gm-music-ducker", daemon=True)
            self._thread.start()

    def pause_for_mic(self) -> None:
        """Non-blocking: queue pause of whatever media is playing right now."""
        if not self.available:
            return
        self.start()
        self._queue.put("pause")

    def resume_for_mic(self) -> None:
        """Non-blocking: queue resume of sessions paused by pause_for_mic()."""
        if not self.available:
            return
        self._queue.put("resume")

    def close(self, timeout: float = 2.0) -> None:
        """Stop worker after draining queued commands; resume anything still paused."""
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is None:
            return
        self._queue.put("stop")
        if thread is not threading.current_thread():
            thread.join(timeout=max(0.1, timeout))

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "available": self.available,
                "paused_sessions": [sid for sid, _ in self._paused],
                "last_action": self._last_action,
                "last_at": self._last_at,
                "error": self._last_error or (_WINRT_ERROR if not self.available else None),
            }

    # ------------------------------------------------------------ worker thread
    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while True:
                command = self._queue.get()
                if command == "stop":
                    break
                try:
                    if command == "pause":
                        loop.run_until_complete(self._pause_playing())
                    elif command == "resume":
                        loop.run_until_complete(self._resume_paused())
                except Exception as exc:  # noqa: BLE001 - media service failure must never break PTT
                    with self._lock:
                        self._last_error = f"{type(exc).__name__}: {exc}"
                    LOG.debug("System media control failed: %s", exc, exc_info=True)
            # Never leave music paused because GRIDMIND is closing.
            if self._paused:
                with contextlib.suppress(Exception):
                    loop.run_until_complete(self._resume_paused())
        finally:
            with contextlib.suppress(Exception):
                loop.close()

    async def _pause_playing(self) -> None:
        with self._lock:
            if self._paused:
                return  # already paused by an active microphone session
        manager = await _SessionManager.request_async()
        paused: list[tuple[str, Any]] = []
        for session in manager.get_sessions():
            try:
                info = session.get_playback_info()
                if int(info.playback_status) != _PLAYING or not info.controls.is_pause_enabled:
                    continue
                if await session.try_pause_async():
                    paused.append((str(session.source_app_user_model_id), session))
            except Exception as exc:  # noqa: BLE001 - skip one misbehaving player
                LOG.debug("Skip media session on pause: %s", exc)
        with self._lock:
            self._paused = paused
            self._last_action = "paused" if paused else "nothing_playing"
            self._last_at = time.monotonic()
            self._last_error = None

    async def _resume_paused(self) -> None:
        with self._lock:
            paused, self._paused = self._paused, []
        resumed: list[str] = []
        for sid, session in paused:
            try:
                info = session.get_playback_info()
                # Only resume if it is still paused: if the user manually hit
                # play during the hold, do not toggle music back off.
                if int(info.playback_status) != _PAUSED or not info.controls.is_play_enabled:
                    continue
                if await session.try_play_async():
                    resumed.append(sid)
            except Exception as exc:  # noqa: BLE001
                LOG.debug("Skip media session on resume: %s", exc)
        with self._lock:
            self._last_action = "resumed" if resumed else ("resume_skipped" if paused else "nothing_to_resume")
            self._last_at = time.monotonic()
            self._last_error = None


class SpeechMusicDucker:
    """Scale external media volume while the engineer is speaking.

    Remembers each session's original volume, sets original * level while
    speech is active, and restores the original afterward. Unlike
    SystemMusicController this never pauses playback. Runs COM / pycaw on a
    dedicated MTA thread so PTT and playback threads are never blocked.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[str, float]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._ducked: list[tuple[Any, str, float, float]] = []  # session, name, original, applied
        self._active = False
        self._last_action = "idle"
        self._last_at: float | None = None
        self._last_error: str | None = None
        self._level = 0.35

    @property
    def available(self) -> bool:
        return _AudioUtilities is not None and _comtypes is not None

    def start(self) -> None:
        if not self.available:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="gm-speech-music-duck", daemon=True)
            self._thread.start()

    def duck(self, level: float) -> None:
        """Speech started: lower external sessions to original * level."""
        if not self.available:
            return
        self.start()
        self._queue.put(("duck", max(0.0, min(1.0, float(level)))))

    def update_level(self, level: float) -> None:
        """Slider changed: update current ducking target without re-capturing originals."""
        if not self.available:
            return
        self._queue.put(("level", max(0.0, min(1.0, float(level)))))

    def restore(self) -> None:
        """Speech ended/cancelled: restore every original volume."""
        if not self.available:
            return
        self._queue.put(("restore", 0.0))

    def close(self, timeout: float = 2.0) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is None:
            return
        self._queue.put(("stop", 0.0))
        if thread is not threading.current_thread():
            thread.join(timeout=max(0.1, timeout))

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "available": self.available,
                "active": self._active,
                "level": round(self._level, 3),
                "ducked_sessions": [name for _, name, _, _ in self._ducked],
                "last_action": self._last_action,
                "last_at": self._last_at,
                "error": self._last_error or (_VOLUME_ERROR if not self.available else None),
            }

    def _run(self) -> None:
        initialized = False
        if self.available:
            with contextlib.suppress(Exception):
                _comtypes.CoInitialize()
                initialized = True
        try:
            while True:
                command, level = self._queue.get()
                if command == "stop":
                    break
                try:
                    if command == "duck":
                        self._apply_duck(level)
                    elif command == "level":
                        self._apply_level(level)
                    elif command == "restore":
                        self._apply_restore()
                except Exception as exc:  # noqa: BLE001 - never affect playback/PTT
                    with self._lock:
                        self._last_error = f"{type(exc).__name__}: {exc}"
                    LOG.debug("Speech music ducking failed: %s", exc, exc_info=True)
            # Application shutdown or worker stop: always put external audio back.
            with contextlib.suppress(Exception):
                self._apply_restore()
        finally:
            if initialized:
                with contextlib.suppress(Exception):
                    _comtypes.CoUninitialize()

    def _apply_duck(self, level: float) -> None:
        with self._lock:
            self._level = level
            if self._ducked:
                self._active = True
                entries = list(self._ducked)
            else:
                entries = []
        if entries:
            for session, name, original, applied in entries:
                target = original * level
                session.SimpleAudioVolume.SetMasterVolume(float(target), None)
                with self._lock:
                    for i, (s, n, o, a) in enumerate(self._ducked):
                        if n == name and o == original:
                            self._ducked[i] = (s, n, o, target)
                            break
            with self._lock:
                self._last_action = "ducked"
                self._last_at = time.monotonic()
                self._last_error = None
            return
        now_ducked: list[tuple[Any, str, float, float]] = []
        own_pid = os.getpid()
        for session in _AudioUtilities.GetAllSessions():
            try:
                volume = getattr(session, "SimpleAudioVolume", None)
                if volume is None:
                    continue
                pid = int(getattr(session, "ProcessId", 0) or 0)
                if pid in {0, own_pid}:
                    continue
                process = getattr(session, "Process", None)
                name = ""
                if process is not None:
                    with contextlib.suppress(Exception):
                        name = str(process.name() or "")
                    if not name:
                        name = str(getattr(process, "name", "") or "")
                if name.lower() in _PROTECTED_PROCESSES:
                    continue
                original = float(volume.GetMasterVolume())
                target = max(0.0, min(1.0, original * level))
                if abs(target - original) > 0.005:
                    volume.SetMasterVolume(target, None)
                    now_ducked.append((session, name or f"pid:{pid}", original, target))
            except Exception as exc:  # noqa: BLE001
                LOG.debug("Skip session on speech duck: %s", exc)
        with self._lock:
            self._ducked = now_ducked
            self._active = bool(now_ducked)
            self._last_action = "ducked" if now_ducked else "no_external_music"
            self._last_at = time.monotonic()
            self._last_error = None

    def _apply_level(self, level: float) -> None:
        with self._lock:
            self._level = level
            entries = list(self._ducked)
            self._ducked = []
        if not entries:
            return
        updated: list[tuple[Any, str, float, float]] = []
        for session, name, original, _old in entries:
            target = max(0.0, min(1.0, original * level))
            with contextlib.suppress(Exception):
                session.SimpleAudioVolume.SetMasterVolume(float(target), None)
            updated.append((session, name, original, target))
        with self._lock:
            self._ducked = updated
            self._last_action = "level_updated"
            self._last_at = time.monotonic()

    def _apply_restore(self) -> None:
        with self._lock:
            entries, self._ducked = self._ducked, []
            self._active = False
            self._last_action = "restored" if entries else "idle"
            self._last_at = time.monotonic()
        for session, name, original, _applied in entries:
            try:
                session.SimpleAudioVolume.SetMasterVolume(float(original), None)
            except Exception as exc:  # noqa: BLE001
                LOG.debug("Skip session on speech restore: %s", exc)
