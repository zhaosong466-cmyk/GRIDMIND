"""Original synthesized 'telemetry link is online' notification cue.

Distinct from the PTT open/close radio chirps: three bright, gentle ascending
confirmation notes (A5–D6–G6) with soft envelopes, 48 kHz mono s16 WAV.
No copyrighted samples or recordings are used.
"""
from __future__ import annotations

import io
import math
import struct
import wave
from typing import Final

SAMPLE_RATE: Final[int] = 48000
SAFE_PEAK: Final[float] = 0.30
DEFAULT_VOLUME: Final[float] = 0.8


def _tone(freq: float, duration: float, sr: int, gain: float) -> list[float]:
    n = int(sr * duration)
    out: list[float] = []
    attack = max(1, int(sr * 0.010))
    release = max(1, int(sr * 0.060))
    for i in range(n):
        t = i / sr
        env = 1.0
        if i < attack:
            env = 0.5 - 0.5 * math.cos(math.pi * i / attack)
        elif i >= n - release:
            env = 0.5 + 0.5 * math.cos(math.pi * (i - (n - release)) / release)
        # Fundamental + quiet second harmonic gives a clean instrument-link tone.
        v = math.sin(2 * math.pi * freq * t) + 0.18 * math.sin(2 * math.pi * freq * 2 * t)
        out.append(v * env * gain)
    return out


def synthesize_samples(volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> list[int]:
    if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(float(volume)):
        raise ValueError("volume 必须是 0–1 数值")
    vol = max(0.0, min(1.0, float(volume)))
    if sample_rate not in (48000, 44100):
        raise ValueError("sample_rate 仅支持 48000 或 44100")
    notes = [(880.00, 0.085), (1174.66, 0.105), (1567.98, 0.145)]
    gap = [0.0] * int(sample_rate * 0.028)
    raw: list[float] = []
    for idx, (freq, dur) in enumerate(notes):
        if idx:
            raw.extend(gap)
        raw.extend(_tone(freq, dur, sample_rate, 1.0 if idx < 2 else 0.82))
    peak = max((abs(x) for x in raw), default=0.0)
    scale = (SAFE_PEAK * vol / peak) if peak > 0 else 0.0
    out: list[int] = []
    for x in raw:
        v = int(round(x * scale * 32767.0))
        out.append(max(-32768, min(32767, v)))
    return out


def synthesize_bytes(volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> bytes:
    samples = synthesize_samples(volume=volume, sample_rate=sample_rate)
    payload = struct.pack("<%dh" % len(samples), *samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sample_rate); w.writeframes(payload)
    return buf.getvalue()
