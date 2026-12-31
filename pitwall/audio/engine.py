"""Low-latency local audio runtime for GRIDMIND.

Threads:
  * PortAudio callback: only copies 20 ms frames / updates a tiny PTT buffer.
  * capture worker: WebRTC VAD endpointing + echo-aware barge-in detection.
  * ASR worker: local faster-whisper, optional opt-in cloud fallback.
  * playback worker: chimes and streamed TTS sentences, cancellable per token.
  * global hotkey listener: pynput low-level keyboard hook.

No audio is written to disk; the only generated audio artifacts are transient
radio cue WAVs in the workspace cache and TTS bytes held in memory.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import math
import os
import queue
import threading
import time
import uuid
import wave
from collections import deque
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..config import AUDIO_CACHE_DIR, Config, normalize_key_name
from ..gamepad import gamepad_button_label, normalize_gamepad_button, telemetry_button_pressed
from . import chime, online_chime
from .music_ducker import SpeechMusicDucker, SystemMusicController

try:  # Keep the module importable for headless unit tests.
    import sounddevice as sd
except Exception as _exc:  # noqa: BLE001
    sd = None  # type: ignore[assignment]
    _SD_IMPORT_ERROR = str(_exc)
else:
    _SD_IMPORT_ERROR = ""

try:
    import webrtcvad
except Exception as _exc:  # noqa: BLE001
    webrtcvad = None  # type: ignore[assignment]
    _VAD_IMPORT_ERROR = str(_exc)
else:
    _VAD_IMPORT_ERROR = ""

try:
    from pynput import keyboard as pynput_keyboard
except Exception as _exc:  # noqa: BLE001
    pynput_keyboard = None  # type: ignore[assignment]
    _PYNPUT_IMPORT_ERROR = str(_exc)
else:
    _PYNPUT_IMPORT_ERROR = ""

CAPTURE_RATE = 16000
FRAME_MS = 20
FRAME_SAMPLES = CAPTURE_RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2


def _wav_to_float_mono(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"unsupported WAV sample width {width}")
    pcm = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    return pcm, rate


def _pcm_rms(data: bytes | np.ndarray) -> float:
    try:
        arr = np.frombuffer(data, dtype="<i2") if isinstance(data, (bytes, bytearray)) else data
        if arr.size == 0:
            return 0.0
        # Mean-square via float32; data is int16.
        values = arr.astype(np.float32) / 32768.0
        return float(np.sqrt(np.mean(values * values)))
    except Exception:
        return 0.0


class AudioEngine:
    def __init__(
        self,
        config: Config,
        loop: asyncio.AbstractEventLoop | None = None,
        *,
        on_ptt_down: Callable[[], Any] | None = None,
        on_ptt_up: Callable[[], Any] | None = None,
        on_barge_in: Callable[[], Any] | None = None,
        on_voice_activity_end: Callable[[], Any] | None = None,
        on_transcript: Callable[[str], Any] | None = None,
        on_voice_notice: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config
        self.loop = loop
        self._callbacks: dict[str, Callable[..., Any] | None] = {
            "on_ptt_down": on_ptt_down, "on_ptt_up": on_ptt_up, "on_barge_in": on_barge_in,
            "on_voice_activity_end": on_voice_activity_end, "on_transcript": on_transcript,
            "on_voice_notice": on_voice_notice,
        }
        self._started = False
        self._closing = False
        self._engine_state = "offline"
        self._last_error: str | None = None

        # Audio state
        self._tts: Any = None
        self._asr: Any = None
        self._tts_available = False
        self._tts_info = "未初始化"
        self._asr_available = False
        self._asr_info = "未初始化"
        self._input_devices: list[dict[str, Any]] = []
        self._output_devices: list[dict[str, Any]] = []

        # Playback
        self._play_q: queue.Queue[tuple[str, Any, int | None]] = queue.Queue(maxsize=24)
        self._speech_token: int | None = None
        self._cancel_seq = 0
        self._cue_seq = 0
        self._tts_active = False
        self._cue_active = False
        self._current_kind: str | None = None
        self._current_wav: tuple[np.ndarray, int] | None = None
        self._ack_pcm: tuple[np.ndarray, int] | None = None
        self._play_thread: threading.Thread | None = None
        self._sound_lock = threading.RLock()

        # Capture / hotkeys
        self._stream_lock = threading.RLock()
        self._stream: Any = None
        self._stream_mode: str | None = None
        self._raw_queue: queue.Queue[tuple[float, bytes]] = queue.Queue(maxsize=220)
        self._buf_lock = threading.RLock()
        self._ptt_active = False
        self._ptt_sources: set[str] = set()
        self._source_lock = threading.RLock()
        self._telemetry_gamepad_mask = 0
        self._telemetry_gamepad_pressed = False
        self._telemetry_gamepad_seen_at: float | None = None
        self._music_ducker = SystemMusicController()
        self._speech_ducker = SpeechMusicDucker()
        self._speech_duck_lock = threading.RLock()
        self._speech_duck_active = False
        self._speech_restore_timer: threading.Timer | None = None
        self._speech_restore_generation = 0
        self._ptt_collecting = False
        self._ptt_buffer = bytearray()
        self._ptt_record_after = 0.0
        self._ptt_started_at = 0.0
        self._level = 0.0
        self._level_at = 0.0
        self._capture_thread: threading.Thread | None = None
        self._asr_thread: threading.Thread | None = None
        self._asr_queue: queue.Queue[tuple[bytes, int]] = queue.Queue(maxsize=4)
        self._hotkey_listener: Any = None
        self._hotkey_is_down = False
        self._last_transcript: str | None = None
        self._asr_busy = False
        self._vad: Any = None
        self._utterance_active = False
        self._utterance_pcm = bytearray()
        self._barge_candidate_ms = 0
        self._echo_floor = 0.02
        self._last_barge_at = 0.0
        self._warmup_busy = False

    # --------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._closing = False
        self._engine_state = "starting"
        self._init_components()
        self._play_thread = threading.Thread(target=self._playback_loop, name="gm-playback", daemon=True)
        self._play_thread.start()
        self._capture_thread = threading.Thread(target=self._capture_loop, name="gm-capture", daemon=True)
        self._capture_thread.start()
        self._asr_thread = threading.Thread(target=self._asr_loop, name="gm-asr", daemon=True)
        self._asr_thread.start()
        self._start_hotkeys()
        if self.config.get("pause_music_on_mic", True):
            self._music_ducker.start()
        if self._speech_duck_factor() < 1.0:
            self._speech_ducker.start()
        if self.config.get("mic_mode") == "always_on":
            self._open_input_stream("always_on")
        self._engine_state = "ready"
        threading.Thread(target=self._warmup_models, name="gm-warmup", daemon=True).start()

    def shutdown(self) -> None:
        self._closing = True
        self._started = False
        self._close_hotkeys()
        with self._stream_lock:
            self._stop_input_stream()
        self._music_ducker.close()
        self._speech_ducker.close()
        self._cancel_seq += 1
        self._cue_seq += 1
        try:
            self._play_q.put_nowait(("stop", None, None))
        except queue.Full:
            pass
        # Unblock ASR worker queue and capture queue.
        with contextlib.suppress(Exception):
            self._asr_queue.put_nowait((b"", CAPTURE_RATE))
        self._engine_state = "stopped"

    def _init_components(self) -> None:
        self._init_tts()
        self._init_asr()
        self._refresh_devices()
        self._init_vad()
        # Pre-render chimes once; volumes are applied during synthesis for preview/use.
        try:
            chime.ensure_chime_files(AUDIO_CACHE_DIR, volume=0.8)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"提示音生成失败：{exc}"

    def _init_vad(self) -> None:
        if webrtcvad is None:
            self._vad = None
            self._last_error = f"VAD 不可用：{_VAD_IMPORT_ERROR}"
            return
        try:
            self._vad = webrtcvad.Vad(2)
        except Exception as exc:  # noqa: BLE001
            self._vad = None
            self._last_error = f"VAD 初始化失败：{exc}"

    def _init_tts(self) -> None:
        try:
            from .bilingual import BilingualLocalTTS
            self._tts = BilingualLocalTTS(rate=float(self.config.get("tts_rate") or 1.0), use_sapi_fallback=True)
            self._apply_voice_profile()
            ok, info = self._tts.available()
            self._tts_available = bool(ok)
            self._tts_info = str(info)
        except Exception as exc:  # noqa: BLE001
            self._tts = None
            self._tts_available = False
            self._tts_info = f"TTS 初始化失败：{exc}"

    def _desired_voice_profile(self) -> str:
        cfg_prof = str(self.config.get("tts_voice_profile") or "auto").strip()
        if cfg_prof and cfg_prof != "auto":
            return cfg_prof
        style = str(self.config.get("dialogue_style") or "default").strip()
        if style == "gp_lambiase":
            return "gp_baritone"
        if style in ("gp_audio_replay", "gp_lambiase_en") or style.endswith("_en") or style.endswith("_audio_replay"):
            # Pure English / original replay modes use northern English male (~119 Hz natural pitch).
            return "male_clear"
        if style == "marcus_mercedes":
            return "marcus_warm"
        if style == "bono_mercedes":
            return "bono_warm"
        if style == "adami_ferrari":
            return "adami_steady"
        if style == "bozzi_ferrari":
            return "bozzi_clear"
        if style == "santi_ferrari":
            return "santi_steady"
        if style == "will_joseph":
            return "will_bright"
        if style == "tom_stallard":
            return "tom_calm"
        # Original default and English-original keep the original female voice ("其他与原版不变").
        return "female_default"

    def _apply_voice_profile(self) -> None:
        if self._tts is None or not hasattr(self._tts, "apply_profile"):
            return
        try:
            self._tts.apply_profile(self._desired_voice_profile())
            self._tts.rate = float(self.config.get("tts_rate") or 1.0)
            ok, info = self._tts.available()
            if ok:
                self._tts_available = True
            self._tts_info = str(info)
        except Exception:
            pass

    def _init_asr(self) -> None:
        try:
            from .asr import LocalASR
            # auto (default) lets Whisper detect the spoken language and
            # transcribe verbatim: English stays English, Chinese stays Chinese.
            lang = str(self.config.get("asr_language") or "auto")
            # 不传 initial_prompt：Whisper 在按键误触/静音/低噪声短音频上会把提示词
            # 原样复述成转写（如“车手用简体中文提问”），随后被当作玩家提问发给 AI。
            # 领域缩写由模型本身识别；宁可不做提示词偏置，也不让提示词污染对话。
            self._asr = LocalASR(
                model_dir=str(self.config.get("asr_model") or ""),
                compute_type=str(self.config.get("asr_compute_type") or "int8"),
                language=lang, device="cpu", beam_size=1, cpu_threads=min(8, os.cpu_count() or 4),
            )
            ok, info = self._asr.available()
            self._asr_available = bool(ok)
            self._asr_info = str(info)
        except Exception as exc:  # noqa: BLE001
            self._asr = None
            self._asr_available = False
            self._asr_info = f"ASR 初始化失败：{exc}"

    def _warmup_models(self) -> None:
        if self._closing:
            return
        self._warmup_busy = True
        try:
            if self._asr is not None and self._asr_available:
                self._asr.load()
        except Exception:
            pass
        try:
            if self._tts is not None and self._tts_available and not self._closing:
                if hasattr(self._tts, "warmup"):
                    self._tts.warmup()
                else:
                    self._tts.synthesize("系统就绪。")
                self._prepare_ack_clip()
        except Exception:
            pass
        finally:
            self._warmup_busy = False

    def _refresh_devices(self) -> None:
        self._input_devices, self._output_devices = [], []
        if sd is None:
            return
        try:
            default_in, default_out = sd.default.device
        except Exception:
            default_in, default_out = -1, -1
        try:
            devices = sd.query_devices()
            hostapis = sd.query_hostapis()
        except Exception:
            return
        for i, d in enumerate(devices):
            name = str(d.get("name") or f"设备 {i}")
            api_idx = int(d.get("hostapi", -1))
            api_name = hostapis[api_idx]["name"] if 0 <= api_idx < len(hostapis) else ""
            label = f"{name} · {api_name}" if api_name else name
            if int(d.get("max_input_channels", 0)) > 0:
                self._input_devices.append({"index": i, "name": label, "default": i == default_in})
            if int(d.get("max_output_channels", 0)) > 0:
                self._output_devices.append({"index": i, "name": label, "default": i == default_out})

    def devices(self) -> dict[str, Any]:
        return {"input": list(self._input_devices), "output": list(self._output_devices)}

    # --------------------------------------------------------------- callbacks
    def _dispatch(self, name: str, *args: Any) -> None:
        cb = self._callbacks.get(name)
        if cb is None or self.loop is None or self.loop.is_closed():
            return

        def runner() -> None:
            try:
                result = cb(*args)
                if asyncio.iscoroutine(result):
                    asyncio.create_task(result)
            except Exception:
                pass

        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(runner)

    # --------------------------------------------------------------- hotkeys
    def _key_name(self, key: Any) -> str | None:
        try:
            if isinstance(key, pynput_keyboard.Key):
                return normalize_key_name(getattr(key, "name", "") or "")
            char = getattr(key, "char", None)
            if char:
                return normalize_key_name(char)
            vk = getattr(key, "vk", None)
            if vk is not None and pynput_keyboard is not None:
                # Common virtual-key fallback for letters/digits.
                if 0x30 <= vk <= 0x39:
                    return chr(vk)
                if 0x41 <= vk <= 0x5A:
                    return chr(vk).lower()
        except Exception:
            return None
        return None

    def _start_hotkeys(self) -> None:
        if pynput_keyboard is None:
            self._last_error = f"全局快捷键不可用：{_PYNPUT_IMPORT_ERROR}"
            return

        def on_press(key: Any) -> None:
            try:
                if self._closing:
                    return
                name = self._key_name(key)
                target = normalize_key_name(self.config.get("ptt_key") or "F9")
                if name != target:
                    return
                if self._hotkey_is_down:
                    return
                self._hotkey_is_down = True
                self.ptt_press("keyboard")
            except Exception:
                pass

        def on_release(key: Any) -> None:
            try:
                name = self._key_name(key)
                target = normalize_key_name(self.config.get("ptt_key") or "F9")
                if name == target:
                    self._hotkey_is_down = False
                    self.ptt_release("keyboard")
            except Exception:
                pass

        try:
            listener = pynput_keyboard.Listener(on_press=on_press, on_release=on_release)
            listener.daemon = True
            listener.start()
            self._hotkey_listener = listener
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"全局快捷键监听失败：{exc}"

    def _close_hotkeys(self) -> None:
        listener = self._hotkey_listener
        self._hotkey_listener = None
        if listener is not None:
            with contextlib.suppress(Exception):
                listener.stop()

    def update_gamepad_mask(self, mask: int) -> None:
        """Apply game-reported BUTN button status (no XInput/Steam Input hook)."""
        if self._closing:
            return
        mask = int(mask or 0) & 0xFFFFFFFF
        binding = normalize_gamepad_button(self.config.get("ptt_gamepad_button") or "")
        pressed = bool(binding) and telemetry_button_pressed(binding, mask)
        self._telemetry_gamepad_mask = mask
        self._telemetry_gamepad_seen_at = time.monotonic()
        if pressed == self._telemetry_gamepad_pressed:
            return
        self._telemetry_gamepad_pressed = pressed
        try:
            if pressed:
                self.ptt_press("gamepad")
            else:
                self.ptt_release("gamepad")
        except Exception:
            pass

    # --------------------------------------------------------------- PTT path
    def ptt_press(self, source: str | None = None) -> None:
        """Called from hotkey/listener or UI thread. Fast, non-blocking as far as possible."""
        if self._closing:
            return
        with self._source_lock:
            self._ptt_sources.add(source or "manual")
            if self._ptt_active:
                return
            self._ptt_active = True
        now = time.monotonic()
        self._last_transcript = None
        # 1) Immediately yield playback and drain queued speech so the microphone
        #    does not capture the engineer talking over the driver.
        self._interrupt_tts_for_ptt()
        # 2) Radio-open cue; only if enabled. The record gate waits for this cue
        #    so its beep is not sent to ASR as the first syllable.
        chime_ms = 0
        if self.config.get("radio_chime_enabled"):
            self._enqueue_cue("open")
            chime_ms = int(chime.CHIME_DURATIONS.get("open", 0.3) * 1000) + 25
        with self._buf_lock:
            self._ptt_buffer.clear()
            self._ptt_started_at = now
            self._ptt_record_after = time.monotonic() + chime_ms / 1000.0
            self._ptt_collecting = True
        # Always-on may have older unprocessed frames in flight. Never let them
        # leak into the manual PTT utterance.
        while True:
            try:
                self._raw_queue.get_nowait()
            except queue.Empty:
                break
        self._dispatch("on_ptt_down")
        # 3) Prioritize the driver microphone. Opening the stream is deferred until
        #    after the cue is enqueued; on Windows this typically takes tens of ms.
        try:
            self._ensure_input_for_ptt()
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"麦克风打开失败：{exc}"
            self._dispatch("on_voice_notice", f"无法打开麦克风：{self._short_error(exc)}", "alert")

    def ptt_release(self, source: str | None = None) -> None:
        with self._source_lock:
            if source is None:
                self._ptt_sources.clear()
            else:
                self._ptt_sources.discard(source)
                if self._ptt_sources:
                    return
            if not self._ptt_active:
                return
            self._ptt_active = False
        now = time.monotonic()
        with self._buf_lock:
            self._ptt_collecting = False
            pcm = bytes(self._ptt_buffer)
            self._ptt_buffer.clear()
            started = self._ptt_started_at
        # We own the stream for this press. In always-on mode the stream stays up;
        # otherwise stop capture immediately after the held button is released.
        if self.config.get("mic_mode") != "always_on":
            with self._stream_lock:
                self._stop_input_stream()
        self._dispatch("on_ptt_up")
        if self.config.get("radio_chime_enabled"):
            self._enqueue_cue("close")
        duration = now - started
        if len(pcm) < int(CAPTURE_RATE * 2 * 0.25) or _pcm_rms(pcm) < 0.003:
            self._dispatch("on_voice_notice", "按键时间太短或没有听到声音。请按住快捷键说话，说完再松开。", "info")
            return
        self._submit_utterance(pcm, CAPTURE_RATE)

    # --------------------------------------------------------------- capture stream
    def _ensure_input_for_ptt(self) -> None:
        if sd is None:
            raise RuntimeError(_SD_IMPORT_ERROR or "sounddevice 未安装")
        with self._stream_lock:
            if self._stream is None or self._stream_mode is None:
                self._open_input_stream("push_to_talk", start=True)
                return
            # Always-on stream already running; PTT path takes priority in callback.
            try:
                if not getattr(self._stream, "active", False):
                    self._stream.start()
            except Exception as exc:  # noqa: BLE001
                self._stop_input_stream()
                raise exc

    def _resolve_input_device(self) -> Any:
        configured = self.config.get("input_device")
        if configured is not None:
            return configured
        return None

    def _open_input_stream(self, mode: str, *, start: bool = True) -> None:
        if sd is None or self._closing:
            return
        with self._stream_lock:
            if self._stream is not None and self._stream_mode == mode:
                if start and not getattr(self._stream, "active", False):
                    with contextlib.suppress(Exception):
                        self._stream.start()
                        self._pause_music_for_mic()
                return
            self._stop_input_stream()
            device = self._resolve_input_device()
            try:
                stream = sd.InputStream(
                    samplerate=CAPTURE_RATE, channels=1, dtype="int16", blocksize=FRAME_SAMPLES,
                    device=device, callback=self._raw_callback, latency="low",
                )
                if start:
                    stream.start()
                self._stream = stream
                self._stream_mode = mode
                self._last_error = None
            except Exception as exc:  # noqa: BLE001
                # Some drivers reject explicit low latency or 16 kHz. Retry robust defaults.
                try:
                    stream = sd.InputStream(
                        samplerate=CAPTURE_RATE, channels=1, dtype="int16", blocksize=FRAME_SAMPLES,
                        device=device, callback=self._raw_callback,
                    )
                    if start:
                        stream.start()
                    self._stream = stream
                    self._stream_mode = mode
                    self._last_error = None
                except Exception as second:  # noqa: BLE001
                    self._stream = None
                    self._stream_mode = None
                    self._last_error = f"无法打开输入设备：{self._short_error(second)}"
                    raise second
            self._pause_music_for_mic()

    def _pause_music_for_mic(self) -> None:
        if not self.config.get("pause_music_on_mic", True):
            return
        try:
            self._music_ducker.pause_for_mic()
        except Exception:
            pass

    def _resume_music_for_mic(self) -> None:
        if not self.config.get("pause_music_on_mic", True):
            return
        try:
            self._music_ducker.resume_for_mic()
        except Exception:
            pass

    def _stop_input_stream(self) -> None:
        with self._stream_lock:
            stream, self._stream = self._stream, None
            mode, self._stream_mode = self._stream_mode, None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.stop()
            with contextlib.suppress(Exception):
                stream.close()
            # Capture stream closed => microphone no longer in use: resume only
            # the external media sessions that we paused when it opened.
            self._resume_music_for_mic()
        # Clear stale always-on frames so a new hold/mode never transcribes old audio.
        while True:
            try:
                self._raw_queue.get_nowait()
            except queue.Empty:
                break
        self._utterance_active = False
        self._utterance_pcm.clear()
        self._barge_candidate_ms = 0

    def _raw_callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        try:
            arr = np.asarray(indata)
            pcm = arr.astype("<i2", copy=False).tobytes()
            now = time.monotonic()
            rms = _pcm_rms(arr.reshape(-1))
            self._level = min(1.0, rms * 4.2)
            self._level_at = now
            with self._buf_lock:
                collecting = self._ptt_collecting and now >= self._ptt_record_after
                if collecting:
                    if len(self._ptt_buffer) < CAPTURE_RATE * 2 * 25:  # bounded: max 25 s
                        self._ptt_buffer.extend(pcm)
                    return
                ptt_owned = self._ptt_active or self._ptt_collecting
            if ptt_owned:
                return
            if self._stream_mode == "always_on":
                try:
                    self._raw_queue.put_nowait((now, pcm))
                except queue.Full:
                    with contextlib.suppress(queue.Empty):
                        self._raw_queue.get_nowait()
                    with contextlib.suppress(queue.Full):
                        self._raw_queue.put_nowait((now, pcm))
        except Exception:
            pass

    # --------------------------------------------------------------- playback
    def _speech_duck_factor(self) -> float:
        try:
            amount = float(self.config.get("music_duck_amount", 0.65))
        except (TypeError, ValueError):
            amount = 0.65
        return round(max(0.0, min(1.0, 1.0 - amount)), 4)

    def _speech_audio_started(self) -> None:
        self._tts_active = True
        with self._speech_duck_lock:
            self._speech_restore_generation += 1
            timer, self._speech_restore_timer = self._speech_restore_timer, None
            if timer is not None:
                timer.cancel()
            if self._closing:
                return
            factor = self._speech_duck_factor()
            if factor >= 0.999:
                return
            should_duck = not self._speech_duck_active
            if should_duck:
                self._speech_duck_active = True
        if should_duck:
            self._speech_ducker.duck(factor)

    def _speech_audio_finished(self) -> None:
        self._tts_active = False
        with self._speech_duck_lock:
            if self._closing or not self._speech_duck_active:
                return
            self._speech_restore_generation += 1
            generation = self._speech_restore_generation
            timer, self._speech_restore_timer = self._speech_restore_timer, None
            if timer is not None:
                timer.cancel()
            timer = threading.Timer(0.45, self._restore_speech_duck_if_idle, args=(generation,))
            timer.daemon = True
            timer.name = "gm-music-restore"
            self._speech_restore_timer = timer
            timer.start()

    def _restore_speech_duck_if_idle(self, generation: int) -> None:
        with self._speech_duck_lock:
            if generation != self._speech_restore_generation or self._tts_active or self._closing or not self._speech_duck_active:
                return
            self._speech_duck_active = False
            self._speech_restore_timer = None
        self._speech_ducker.restore()

    def _interrupt_tts_for_ptt(self) -> None:
        self._cancel_seq += 1
        # Reflect the interruption to the UI immediately; the worker may still
        # be finishing a local synthesis call and clears its own flag in finally.
        self._tts_active = False
        self._drain_queue(keep_cues=True)

    def cancel_speech(self) -> None:
        self._cancel_seq += 1
        self._tts_active = False
        self._drain_queue(keep_cues=True)

    def _drain_queue(self, *, keep_cues: bool) -> None:
        kept: list[tuple[str, Any, int | None]] = []
        while True:
            try:
                item = self._play_q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "stop":
                kept.append(item)
            elif kind in {"chime", "chime_preview", "tts_notice"}:
                if keep_cues:
                    kept.append(item)
            # tts, tts_preview and clip_pcm are discarded.
        for item in kept:
            with contextlib.suppress(queue.Full):
                self._play_q.put_nowait(item)

    def play_clip_wav(self, wav_bytes: bytes, token: int | None = None) -> dict[str, Any]:
        """Play pre-rendered WAV bytes (e.g. GP original radio clips) through the output queue.

        Does not depend on TTS model availability. Immediately cancels queued TTS so
        original voice is heard right away, and is interruptible by PTT / cancel_speech.
        """
        if self._closing or not wav_bytes:
            return {"ok": False, "message": "音频引擎未就绪"}
        if sd is None:
            return {"ok": False, "message": "未安装 sounddevice，无法播放原声"}
        if self._ptt_active:
            return {"ok": False, "message": "正在按键收音，松开后才能播放原声"}
        try:
            self._cancel_seq += 1
            self._tts_active = False
            self._drain_queue(keep_cues=True)
            seq_token = int(self._speech_token if token is None else token)
            self._play_q.put_nowait(("clip_pcm", bytes(wav_bytes), seq_token))
            return {"ok": True, "message": "已开始播放 GP 原声片段"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"原声播放失败：{exc}"}

    def set_speech_token(self, token: int) -> None:
        self._speech_token = int(token)

    def enqueue_speech(self, text: str, token: int) -> None:
        text = " ".join(str(text or "").split())
        if not text or self._closing:
            return
        if self._speech_token is None:
            self._speech_token = int(token)
        if int(token) != self._speech_token:
            return
        try:
            self._play_q.put_nowait(("tts", text, int(token)))
        except queue.Full:
            pass

    def enqueue_ack(self) -> None:
        """Queue the pre-synthesized 'Copy, we are checking.' acknowledgement.

        Enqueued before the LLM answer starts, so FIFO playback always finishes
        the ack before the first answer sentence. It is only cancelled by an
        explicit user barge-in/reset/new question, never by answer streaming.
        """
        if self._closing or not self.config.get("tts_enabled"):
            return
        try:
            self._play_q.put_nowait(("ack", True, self._cancel_seq))
        except queue.Full:
            pass

    def _prepare_ack_clip(self) -> None:
        if self._ack_pcm is not None or self._tts is None or not self._tts_available:
            return
        with self._sound_lock:
            if self._ack_pcm is not None:
                return
            try:
                wav = self._tts.synthesize("Copy, we are checking.")
                self._ack_pcm = _wav_to_float_mono(self._bytes_wav(wav))
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"确认语预合成失败：{self._short_error(exc)}"

    @staticmethod
    def _bytes_wav(wav: Any) -> bytes:
        if isinstance(wav, (bytes, bytearray)):
            return bytes(wav)
        from pathlib import Path
        return Path(wav).read_bytes()

    def play_telemetry_cue(self) -> None:
        if self._closing or not self.config.get("telemetry_online_cue_enabled", True):
            return
        self._enqueue_cue("telemetry_online")

    def _enqueue_cue(self, kind: str, *, preview: bool = False) -> None:
        self._cue_seq += 1
        item = ("chime_preview" if preview else "chime", kind, self._cue_seq)
        try:
            self._play_q.put_nowait(item)
        except queue.Full:
            pass

    def preview_chime(self, kind: str = "open") -> dict[str, Any]:
        try:
            key = str(kind or "open").strip().lower()
            slot = "telemetry_online" if key in {"telemetry_online", "online"} else chime.normalize_kind(key)
            if self.config.get("mic_mode") != "always_on":
                self.cancel_speech()
            self._enqueue_cue(slot, preview=True)
            return {"ok": True, "message": "遥测上线提示音试听已开始" if slot == "telemetry_online" else "无线电提示音试听已开始"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"提示音播放失败：{exc}"}

    def enqueue_strategy_saved_chime(self) -> bool:
        """Queue a local confirmation tone for a locked strategy save (no API)."""
        if self._closing:
            return False
        try:
            self._enqueue_cue("close")
            return True
        except Exception:  # noqa: BLE001
            return False

    def enqueue_notice(self, text: str) -> dict[str, Any]:
        """Speak a deterministic local notice (e.g. strategy conflict TTS).

        Independent of AI pause/API state and kept when AI speech is cancelled;
        never uses a remote model. Still interruptible by PTT/barge-in.
        """
        if self._closing:
            return {"ok": False, "message": "音频引擎已关闭"}
        if self._tts is None or not self._tts_available:
            return {"ok": False, "message": f"本地语音不可用：{self._tts_info}"}
        clean = " ".join(str(text or "").split())
        if not clean:
            return {"ok": False, "message": "提示内容为空"}
        try:
            self._play_q.put_nowait(("tts_notice", clean[:300], self._cancel_seq))
            return {"ok": True, "message": "已提交本地语音提示"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"本地语音提示失败：{self._short_error(exc)}"}

    def preview_tts(self, text: str, profile_id: str | None = None) -> dict[str, Any]:
        if not self._tts_available or self._tts is None:
            return {"ok": False, "message": f"本地语音合成不可用：{self._tts_info}"}
        if self._ptt_active:
            return {"ok": False, "message": "正在按键收音，松开后再试听"}
        try:
            self._cancel_seq += 1
            self._tts_active = False
            self._drain_queue(keep_cues=True)
            self._play_q.put_nowait(("tts_preview", str(text or "无线电检查，工程师在线。")[:120], profile_id))
            return {"ok": True, "message": f"正在使用本地语音试听（{self._tts_info}）"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"语音试听失败：{exc}"}

    def _playback_loop(self) -> None:
        while not self._closing:
            try:
                task = self._play_q.get(timeout=0.2)
            except queue.Empty:
                continue
            kind, payload, token = task
            if kind == "stop":
                break
            try:
                if kind in {"chime", "chime_preview"}:
                    seq = token
                    if seq != self._cue_seq:
                        continue
                    volume = float(self.config.get("radio_chime_volume") or 0.72)
                    slot = "telemetry_online" if str(payload) in {"telemetry_online", "online"} else chime.normalize_kind(str(payload))
                    custom_map = self.config.get("custom_cues") if isinstance(self.config.get("custom_cues"), dict) else {}
                    custom_path = None
                    if custom_map.get(slot):
                        with contextlib.suppress(Exception):
                            from ..config import CUSTOM_AUDIO_DIR
                            fp = CUSTOM_AUDIO_DIR / str(custom_map[slot])
                            if fp.exists():
                                custom_path = fp
                    if custom_path is not None:
                        wav_bytes = custom_path.read_bytes()
                        custom_gain = max(0.0, min(1.0, volume))
                    else:
                        if slot == "telemetry_online":
                            wav_bytes = online_chime.synthesize_bytes(volume=max(0.0, min(1.0, volume)))
                        else:
                            wav_bytes = chime.synthesize_bytes(slot, volume=max(0.0, min(1.0, volume)))
                        custom_gain = 1.0
                    pcm, sr = _wav_to_float_mono(wav_bytes)
                    self._cue_active = True
                    self._current_kind = "chime"
                    try:
                        self._play_pcm(pcm, sr, lambda: seq == self._cue_seq and not self._closing, gain=custom_gain)
                    finally:
                        self._cue_active = False
                    self._current_kind = None
                elif kind == "ack":
                    seq = int(token or 0)
                    if seq != self._cancel_seq or self._closing or not self.config.get("tts_enabled"):
                        continue
                    if self._tts is None or not self._tts_available:
                        continue
                    if self._ack_pcm is None:
                        self._prepare_ack_clip()
                    clip = self._ack_pcm
                    if not clip or seq != self._cancel_seq:
                        continue
                    pcm, sr = clip
                    self._speech_audio_started()
                    self._current_kind = "ack"
                    try:
                        self._play_pcm(
                            pcm, sr,
                            lambda: seq == self._cancel_seq and not self._closing,
                            gain=max(0.0, min(1.0, float(self.config.get("tts_volume") or 0.9))),
                        )
                    finally:
                        self._speech_audio_finished()
                    self._current_kind = None
                elif kind == "tts":
                    epoch = int(token or 0)
                    cancel_seq = self._cancel_seq
                    if epoch != self._speech_token or cancel_seq != self._cancel_seq:
                        continue
                    if self._tts is None or not self._tts_available:
                        continue
                    # Don't synthesize into a cancelled generation.
                    if epoch != self._speech_token or cancel_seq != self._cancel_seq:
                        continue
                    wav_bytes = self._tts.synthesize(str(payload), rate=float(self.config.get("tts_rate") or 1.0))
                    if epoch != self._speech_token or cancel_seq != self._cancel_seq:
                        continue
                    pcm, sr = _wav_to_float_mono(wav_bytes)
                    self._current_wav = (pcm, sr)
                    self._speech_audio_started()
                    self._current_kind = "tts"
                    try:
                        self._play_pcm(
                            pcm, sr,
                            lambda: epoch == self._speech_token and cancel_seq == self._cancel_seq and not self._closing,
                            gain=max(0.0, min(1.0, float(self.config.get("tts_volume") or 0.9))),
                        )
                    finally:
                        self._speech_audio_finished()
                        self._current_wav = None
                    self._current_kind = None
                elif kind == "tts_preview":
                    seq = self._cancel_seq
                    if self._tts is None or not self._tts_available:
                        continue
                    prof_override = token if isinstance(token, str) else None
                    try:
                        wav_bytes = self._tts.synthesize(
                            str(payload), rate=float(self.config.get("tts_rate") or 1.0), profile=prof_override,
                        )
                    except TypeError:
                        wav_bytes = self._tts.synthesize(str(payload), rate=float(self.config.get("tts_rate") or 1.0))
                    if seq != self._cancel_seq:
                        continue
                    pcm, sr = _wav_to_float_mono(wav_bytes)
                    self._speech_audio_started()
                    self._current_kind = "tts_preview"
                    try:
                        self._play_pcm(
                            pcm, sr,
                            lambda: seq == self._cancel_seq and not self._ptt_active and not self._closing,
                            gain=max(0.0, min(1.0, float(self.config.get("tts_volume") or 0.9))),
                        )
                    finally:
                        self._speech_audio_finished()
                    self._current_kind = None
                elif kind == "tts_notice":
                    seq = self._cancel_seq
                    if self._tts is None or not self._tts_available or seq != self._cancel_seq or self._ptt_active:
                        continue
                    try:
                        wav_bytes = self._tts.synthesize(str(payload), rate=float(self.config.get("tts_rate") or 1.0))
                    except TypeError:
                        wav_bytes = self._tts.synthesize(str(payload))
                    if seq != self._cancel_seq or self._ptt_active:
                        continue
                    pcm, sr = _wav_to_float_mono(wav_bytes)
                    self._speech_audio_started()
                    self._current_kind = "tts_notice"
                    try:
                        self._play_pcm(
                            pcm, sr,
                            lambda: seq == self._cancel_seq and not self._ptt_active and not self._closing,
                            gain=max(0.0, min(1.0, float(self.config.get("tts_volume") or 0.9))),
                        )
                    finally:
                        self._speech_audio_finished()
                    self._current_kind = None
                elif kind == "clip_pcm":
                    # Pre-rendered radio clip audio: works even without TTS model available.
                    seq = self._cancel_seq
                    pcm, sr = _wav_to_float_mono(bytes(payload))
                    if seq != self._cancel_seq or self._closing or self._ptt_active:
                        continue
                    self._speech_audio_started()
                    self._current_kind = "clip_pcm"
                    try:
                        self._play_pcm(
                            pcm, sr,
                            lambda: seq == self._cancel_seq and not self._ptt_active and not self._closing,
                            gain=max(0.0, min(1.0, float(self.config.get("tts_volume") or 0.9))),
                        )
                    finally:
                        self._speech_audio_finished()
                    self._current_kind = None
            except Exception as exc:  # noqa: BLE001
                self._tts_active = False
                self._cue_active = False
                self._current_kind = None
                self._last_error = f"音频播放失败：{self._short_error(exc)}"

    def _play_pcm(self, pcm: np.ndarray, sr: int, keep_going: Callable[[], bool], gain: float = 1.0) -> None:
        if sd is None:
            raise RuntimeError("sounddevice 未安装")
        data = np.asarray(pcm, dtype=np.float32) * float(gain)
        if data.size == 0:
            return
        device = self.config.get("output_device")
        chunk = max(1, int(sr * 0.012))  # 12 ms: responsive cancellation
        stream = None
        try:
            stream = sd.OutputStream(
                samplerate=sr, channels=1, dtype="float32", device=device,
                blocksize=chunk, latency="low",
            )
            stream.start()
            for i in range(0, data.size, chunk):
                if not keep_going():
                    break
                block = data[i:i + chunk]
                if block.size:
                    stream.write(block.reshape(-1, 1))
        except Exception:
            # Retry once without explicit low-latency/blocksize for quirky drivers.
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.close()
            stream = sd.OutputStream(samplerate=sr, channels=1, dtype="float32", device=device)
            stream.start()
            for i in range(0, data.size, chunk):
                if not keep_going():
                    break
                block = data[i:i + chunk]
                if block.size:
                    stream.write(block.reshape(-1, 1))
        finally:
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.stop()
                with contextlib.suppress(Exception):
                    stream.close()

    # --------------------------------------------------------------- always-on / PTT VAD
    def _capture_loop(self) -> None:
        preroll: deque[bytes] = deque(maxlen=20)
        speaking = False
        speech_ms = 0
        silence_ms = 0
        last_speech_at = 0.0
        frame_bytes = FRAME_BYTES
        while not self._closing:
            try:
                ts, frame = self._raw_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if self._closing:
                break
            if len(frame) < frame_bytes:
                continue
            frame = frame[:frame_bytes]
            # PTT capture has priority; always-on must never double-transcribe it.
            if self._ptt_active or self._ptt_collecting or self.config.get("mic_mode") != "always_on":
                preroll.clear()
                speaking = False
                self._utterance_active = False
                speech_ms = silence_ms = 0
                continue
            if time.monotonic() - ts > 1.5:
                continue
            rms = _pcm_rms(frame)
            tts_now = self._tts_active
            cue_now = self._cue_active
            if cue_now or tts_now or (self._current_kind in {"tts", "tts_preview"}):
                # Echo-aware barge-in while engineer is speaking. Do not feed
                # playback leakage into ASR. A close, sustained, voiced burst
                # above the adaptive echo floor counts as the driver interrupting.
                if speaking:
                    speaking = False
                    self._utterance_active = False
                    speech_ms = silence_ms = 0
                    preroll.clear()
                candidate = False
                if tts_now and not cue_now and self._current_kind != "tts_preview":
                    vad_ok = True
                    if self._vad is not None:
                        with contextlib.suppress(Exception):
                            vad_ok = self._vad.is_speech(frame, CAPTURE_RATE)
                    threshold = max(0.055, min(0.24, self._echo_floor * 1.9 + 0.035))
                    candidate = vad_ok and rms > threshold
                    if candidate:
                        self._barge_candidate_ms += FRAME_MS
                    else:
                        self._barge_candidate_ms = 0
                        # Track speaker leakage slowly; cap so a quiet user isn't hidden forever.
                        self._echo_floor = min(0.18, self._echo_floor * 0.92 + rms * 0.08)
                    now = time.monotonic()
                    if self._barge_candidate_ms >= 100 and now - self._last_barge_at > 0.8:
                        self._last_barge_at = now
                        self._barge_candidate_ms = 0
                        self._interrupt_tts_for_ptt()
                        self._dispatch("on_barge_in")
                        # Start fresh capture after cutting the engineer; keep a short
                        # pre-roll of the detected voice so first syllables are retained.
                        speaking = True
                        self._utterance_active = True
                        self._utterance_pcm = bytearray(frame * 4)
                        speech_ms = FRAME_MS * 4
                        silence_ms = 0
                        last_speech_at = ts
                else:
                    self._barge_candidate_ms = 0
                continue
            # Normal hands-free VAD.
            self._barge_candidate_ms = 0
            try:
                is_speech = self._vad.is_speech(frame, CAPTURE_RATE) if self._vad is not None else rms > 0.02
            except Exception:
                is_speech = rms > 0.02
            voice = bool(is_speech and rms > 0.009)
            if not speaking:
                preroll.append(frame)
                if voice:
                    speaking = True
                    speech_ms = FRAME_MS
                    silence_ms = 0
                    last_speech_at = ts
                    self._utterance_active = True
                    self._utterance_pcm = bytearray(b"".join(preroll))
            else:
                self._utterance_pcm.extend(frame)
                if voice:
                    speech_ms += FRAME_MS
                    silence_ms = 0
                    last_speech_at = ts
                else:
                    silence_ms += FRAME_MS
                should_end = (silence_ms >= 650 and speech_ms >= 160) or len(self._utterance_pcm) >= int(CAPTURE_RATE * 2 * 14.0)
                if should_end:
                    pcm = bytes(self._utterance_pcm)
                    self._utterance_pcm.clear()
                    self._utterance_active = False
                    speaking = False
                    pre_roll_ms = speech_ms
                    speech_ms = silence_ms = 0
                    preroll.clear()
                    if pre_roll_ms >= 160 and _pcm_rms(pcm) > 0.006:
                        self._dispatch("on_voice_activity_end")
                        self._submit_utterance(pcm, CAPTURE_RATE)

    # --------------------------------------------------------------- ASR path
    def _submit_utterance(self, pcm: bytes, sr: int) -> None:
        if self._closing:
            return
        try:
            self._asr_queue.put_nowait((pcm, sr))
        except queue.Full:
            with contextlib.suppress(queue.Empty):
                self._asr_queue.get_nowait()
            with contextlib.suppress(queue.Full):
                self._asr_queue.put_nowait((pcm, sr))

    def _asr_loop(self) -> None:
        while not self._closing:
            try:
                pcm, sr = self._asr_queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._closing or not pcm:
                continue
            self._asr_busy = True
            try:
                self._last_transcript = None
                text = self._transcribe(pcm, sr)
                self._last_transcript = text
                self._dispatch("on_transcript", text or "")
            except Exception as exc:  # noqa: BLE001
                self._last_transcript = None
                self._dispatch("on_voice_notice", f"本地语音识别失败：{self._short_error(exc)}。可检查麦克风或在设置中启用低成本云端识别备份。", "alert")
            finally:
                self._asr_busy = False

    def _transcribe(self, pcm: bytes, sr: int) -> str:
        local_error: Exception | None = None
        if self._asr is not None:
            try:
                text = self._asr.transcribe_pcm16(pcm, sample_rate=sr)
                if text and text.strip():
                    return text.strip()
                # Empty output may be silence; only fall back to cloud if local raised
                # or is unavailable, to avoid paying for misrecognized silence.
                return ""
            except Exception as exc:  # noqa: BLE001
                local_error = exc
        if self.config.get("ai_paused"):
            if local_error is not None:
                raise RuntimeError("AI 已暂停，未调用云端语音识别") from local_error
            raise RuntimeError("AI 已暂停，未调用云端语音识别")
        if self.config.get("cloud_asr_enabled"):
            return self._cloud_transcribe(pcm, sr)
        if local_error is not None:
            raise local_error
        raise RuntimeError(self._asr_info or "本地识别引擎不可用")

    def _cloud_transcribe(self, pcm: bytes, sr: int) -> str:
        """Optional opt-in fallback to a low-cost OpenAI-compatible transcription API."""
        if self.config.get("ai_paused"):
            raise RuntimeError("AI 已暂停，未调用云端语音识别")
        import httpx
        base = str(self.config.get("cloud_asr_base_url") or "").strip().rstrip("/")
        model = str(self.config.get("cloud_asr_model") or "").strip()
        key = str(self.config.get("cloud_asr_api_key") or "").strip()
        if not base or not model:
            raise RuntimeError("云端识别已启用，但未配置 Base URL 或模型名")
        if not base.lower().startswith(("https://", "http://")):
            raise RuntimeError("云端识别 Base URL 格式无效")
        endpoint = base if base.endswith("/audio/transcriptions") else base + "/audio/transcriptions"
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm)
        wav_bytes = buf.getvalue()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        files = {"file": ("utterance.wav", wav_bytes, "audio/wav")}
        data = {"model": model}
        asr_lang = str(self.config.get("asr_language") or "auto").strip().lower()
        if asr_lang not in {"", "auto", "none", "null"}:
            data["language"] = asr_lang[:2]
        timeout = httpx.Timeout(25.0, connect=8.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(endpoint, headers=headers, files=files, data=data)
            if resp.status_code >= 400:
                raise RuntimeError(f"云端识别 HTTP {resp.status_code}")
            payload = resp.json()
            return str(payload.get("text") or payload.get("transcript") or "").strip()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"本地识别不可用且云端识别失败：{self._short_error(exc)}") from exc

    # --------------------------------------------------------------- config/status
    @staticmethod
    def _short_error(exc: Exception) -> str:
        text = str(exc) or type(exc).__name__
        return " ".join(text.split())[:180]

    def apply_settings(self, old: dict[str, Any], changed: dict[str, Any]) -> None:
        mode_changed = "mic_mode" in changed
        input_changed = "input_device" in changed
        tts_rate_changed = "tts_rate" in changed
        asr_changed = any(k in changed for k in ("asr_model", "asr_language", "asr_compute_type"))
        output_changed = "output_device" in changed
        if self._tts is not None and (tts_rate_changed or "tts_engine" in changed):
            with contextlib.suppress(Exception):
                self._tts.rate = float(self.config.get("tts_rate") or 1.0)
        if "tts_voice_profile" in changed or "dialogue_style" in changed:
            self._apply_voice_profile()
        if "ptt_key" in changed:
            self._hotkey_is_down = False
            self.ptt_release("keyboard")
        if "ptt_gamepad_button" in changed:
            self._telemetry_gamepad_pressed = False
            self.ptt_release("gamepad")
        if "pause_music_on_mic" in changed:
            if self.config.get("pause_music_on_mic", True):
                self._music_ducker.start()
                if self._stream is not None:
                    self._music_ducker.pause_for_mic()
            else:
                self._music_ducker.resume_for_mic()
        if "music_duck_amount" in changed:
            factor = self._speech_duck_factor()
            if factor >= 0.999:
                with self._speech_duck_lock:
                    self._speech_restore_generation += 1
                    timer, self._speech_restore_timer = self._speech_restore_timer, None
                    if timer is not None:
                        timer.cancel()
                    self._speech_duck_active = False
                self._speech_ducker.restore()
            else:
                self._speech_ducker.start()
                with self._speech_duck_lock:
                    was_active = self._speech_duck_active
                    if was_active and self._tts_active:
                        self._speech_restore_generation += 1
                        timer, self._speech_restore_timer = self._speech_restore_timer, None
                        if timer is not None:
                            timer.cancel()
                    should_start = not was_active and self._tts_active
                    if should_start:
                        self._speech_duck_active = True
                if was_active:
                    self._speech_ducker.update_level(factor)
                elif should_start:
                    self._speech_ducker.duck(factor)
        if input_changed or mode_changed:
            # Release any stale hold state before changing capture mode/device.
            self._ptt_active = False
            with self._source_lock:
                self._ptt_sources.clear()
            self._ptt_collecting = False
            with self._buf_lock:
                self._ptt_buffer.clear()
            self._refresh_devices()
            with self._stream_lock:
                self._stop_input_stream()
            if self.config.get("mic_mode") == "always_on":
                try:
                    self._open_input_stream("always_on")
                except Exception as exc:  # noqa: BLE001
                    self._last_error = f"无法打开常开麦克风：{self._short_error(exc)}"
                    self._dispatch("on_voice_notice", f"无法打开麦克风：{self._short_error(exc)}", "alert")
        if asr_changed:
            self._init_asr()
            threading.Thread(target=self._warmup_models, name="gm-warmup-asr", daemon=True).start()
        if output_changed:
            # Next playback uses the new device; stop current utterance so it doesn't
            # continue on the old endpoint after the user chose another one.
            self.cancel_speech()
        if tts_rate_changed and self._tts is not None:
            with contextlib.suppress(Exception):
                self._tts.rate = float(self.config.get("tts_rate") or 1.0)

    def status(self) -> dict[str, Any]:
        now = time.monotonic()
        level = self._level if now - self._level_at < 0.25 else 0.0
        tts_active = self._tts_active
        cue_active = self._cue_active
        return {
            "engine_state": self._engine_state,
            "listening": bool(self._ptt_collecting or self._utterance_active),
            "speaking": bool(tts_active),
            "level": round(max(0.0, min(1.0, level)), 3),
            "tts_available": bool(self._tts_available),
            "tts_info": self._tts_info,
            "asr_available": bool(self._asr_available),
            "asr_info": self._asr_info,
            "mic_available": bool(self._stream is not None or self._input_devices),
            "mic_error": self._last_error,
            "last_transcript": self._last_transcript,
            "partial_transcript": None,
            "cue_playing": bool(cue_active),
            "ptt_active": bool(self._ptt_active),
            "hotkeys_available": self._hotkey_listener is not None,
            "ptt_gamepad_button": normalize_gamepad_button(self.config.get("ptt_gamepad_button") or ""),
            "ptt_gamepad_label": gamepad_button_label(self.config.get("ptt_gamepad_button") or ""),
            "gamepad": {
                "available": True, "source": "f1_telemetry_button_status",
                "connected": self._telemetry_gamepad_seen_at is not None,
                "binding": normalize_gamepad_button(self.config.get("ptt_gamepad_button") or ""),
                "binding_label": gamepad_button_label(self.config.get("ptt_gamepad_button") or ""),
                "pressed": bool(self._telemetry_gamepad_pressed),
                "last_mask": self._telemetry_gamepad_mask,
            },
            "music_ducking": {
                "enabled": bool(self.config.get("pause_music_on_mic", True)),
                **self._music_ducker.status(),
            },
            "speech_music_ducking": {
                "amount": round(1.0 - self._speech_duck_factor(), 3),
                "level_factor": self._speech_duck_factor(),
                **self._speech_ducker.status(),
            },
        }
