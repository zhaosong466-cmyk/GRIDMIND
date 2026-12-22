"""GRIDMIND 原创 F1 队内无线电风格提示音（纯数学合成，无任何采样素材）。

本模块不包含、也不复制任何受版权保护的广播、电视、游戏或车队录音：所有波形均由
Python 标准库（math / random / wave）实时计算，固定随机种子，结果可复现。

设计
----
``radio_open``  （按下 PTT，约 0.30 s）
    极轻的静噪起音 -> D6 / F#6 / A6 三个短促上行电子音 -> 细微的带通无线电静噪尾。
``radio_close`` （松开 PTT，约 0.16 s）
    更短的下行双音（G6 -> D6）-> 短静噪尾，明确区别于开启音。

两个音都经过对讲机式宽带带通（约 300–3800 Hz）、温和 tanh 软压缩模拟无线电压缩感，
再归一化到安全峰值。默认 ``volume=0.8`` 时峰值约 -12.4 dBFS（满量程的 24%），
即使 ``volume=1.0`` 峰值也仅 0.30（约 -10.5 dBFS），不会削波、不刺耳。
输出格式：48 kHz（或 44.1 kHz）16-bit signed little-endian、单声道 PCM WAV。

公开接口
--------
``ensure_chime_files(out_dir, volume=0.8, sample_rate=48000) -> {"open": Path, "close": Path}``
    生成/覆盖 ``out_dir/radio_open.wav`` 与 ``out_dir/radio_close.wav``（原子替换），
    返回两个文件的绝对/规范化路径字典，键固定为 ``"open"`` 与 ``"close"``。
``synthesize_bytes(kind, volume=0.8, sample_rate=48000) -> bytes``
    ``kind`` 为 ``"open"`` / ``"radio_open"`` 或 ``"close"`` / ``"radio_close"``；
    返回完整的 WAV 文件字节（含 RIFF 头），不触碰磁盘。
``synthesize_samples(kind, volume=0.8, sample_rate=48000) -> list[int]``
    返回 s16 单声道样本列表（诊断/自测用）。
``write_chime_wav(path, kind, volume=0.8, sample_rate=48000) -> Path``
    把指定提示音写到任意路径。
``normalize_kind(kind) -> "open" | "close"``

参数约束：``volume`` 必须在 [0.0, 1.0] 内（0 输出全零静音 WAV，仍保留正确时长）；
``sample_rate`` 只支持 48000 与 44100。非法参数抛 ``ValueError``。
"""

from __future__ import annotations

import io
import math
import os
import random
import struct
import tempfile
import wave
from pathlib import Path
from typing import Final

__all__ = [
    "CHIME_DURATIONS",
    "CHIME_FILENAMES",
    "DEFAULT_VOLUME",
    "SAFE_PEAK",
    "SAMPLE_RATE",
    "SUPPORTED_SAMPLE_RATES",
    "ensure_chime_files",
    "normalize_kind",
    "synthesize_bytes",
    "synthesize_samples",
    "write_chime_wav",
]

SAMPLE_RATE: Final[int] = 48000
SUPPORTED_SAMPLE_RATES: Final[tuple[int, ...]] = (48000, 44100)
DEFAULT_VOLUME: Final[float] = 0.8
#: 绝对峰值上限（相对满量程 1.0）。volume=1.0 时也不超过该值，约 -10.5 dBFS。
SAFE_PEAK: Final[float] = 0.30

CHIME_FILENAMES: Final[dict[str, str]] = {
    "open": "radio_open.wav",
    "close": "radio_close.wav",
}
CHIME_DURATIONS: Final[dict[str, float]] = {
    "open": 0.304,
    "close": 0.156,
}

_KIND_ALIASES: Final[dict[str, str]] = {
    "open": "open",
    "radio_open": "open",
    "press": "open",
    "ptt_down": "open",
    "close": "close",
    "radio_close": "close",
    "release": "close",
    "ptt_up": "close",
}

# 每个提示音的乐音与静噪设计。频率单位 Hz，时间单位 s。
# open:  D6 -> F#6 -> A6（D 大调三和弦上行三连音，确认“开始发送”）
# close: G6 -> D6（下行双音收束，更短，确认“发送结束”）
_DESIGN: Final[dict[str, dict]] = {
    "open": {
        "notes": ((1174.66, 0.048), (1479.98, 0.048), (1760.00, 0.048)),
        "onset": 0.006,
        "gap": 0.018,
        "attack": 0.0032,
        "release": 0.0070,
        "chirp": 0.010,
        "tail_start": 0.182,
        "tail_tau": 0.044,
        "tail_rms": 0.185,
        "burst_tau": 0.0050,
        "burst_rms": 0.14,
        "total": 0.304,
        "seed": 0x0F125001,
    },
    "close": {
        "notes": ((1567.98, 0.040), (1174.66, 0.040)),
        "onset": 0.004,
        "gap": 0.012,
        "attack": 0.0030,
        "release": 0.0060,
        "chirp": 0.008,
        "tail_start": 0.092,
        "tail_tau": 0.028,
        "tail_rms": 0.16,
        "burst_tau": 0.0040,
        "burst_rms": 0.075,
        "total": 0.156,
        "seed": 0x0F125002,
    },
}

# 底噪（相对主音峰值约 -42 dB），给静噪一点“开着的电台”质感。
_FLOOR_RMS = 0.009
_NOISE_CENTRE_HZ = 2050.0
_NOISE_Q = 0.75
_DRIVE = 1.25


def normalize_kind(kind: str) -> str:
    """把 open/close 及其别名规范为 ``"open"`` 或 ``"close"``。"""
    if not isinstance(kind, str):
        raise ValueError("kind 必须是字符串：'open'（radio_open）或 'close'（radio_close）")
    key = _KIND_ALIASES.get(kind.strip().lower())
    if key is None:
        raise ValueError(f"未知提示音类型 {kind!r}；可选 'open'（radio_open）或 'close'（radio_close）")
    return key


def _validate_volume(volume: float) -> float:
    if isinstance(volume, bool) or not isinstance(volume, (int, float)):
        raise ValueError(f"volume 必须是 0.0–1.0 的数值，收到 {volume!r}")
    value = float(volume)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"volume 必须在 [0.0, 1.0] 内，收到 {volume!r}")
    return value


def _validate_sample_rate(sample_rate: int) -> int:
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int):
        raise ValueError(f"sample_rate 必须是整数，收到 {sample_rate!r}")
    if sample_rate not in SUPPORTED_SAMPLE_RATES:
        raise ValueError(f"sample_rate 仅支持 {SUPPORTED_SAMPLE_RATES}，收到 {sample_rate!r}")
    return sample_rate


def _biquad(samples: list[float], b0: float, b1: float, b2: float, a0: float, a1: float, a2: float) -> list[float]:
    """直接 II 型转置 biquad。"""
    inv_a0 = 1.0 / a0
    b0 *= inv_a0
    b1 *= inv_a0
    b2 *= inv_a0
    a1 *= inv_a0
    a2 *= inv_a0
    z1 = 0.0
    z2 = 0.0
    out: list[float] = []
    append = out.append
    for x in samples:
        y = b0 * x + z1
        z1 = b1 * x - a1 * y + z2
        z2 = b2 * x - a2 * y
        append(y)
    return out


def _lowpass(samples: list[float], cutoff_hz: float, q: float, sample_rate: int) -> list[float]:
    w0 = 2.0 * math.pi * cutoff_hz / sample_rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = (1.0 - cos_w0) * 0.5
    b1 = 1.0 - cos_w0
    b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return _biquad(samples, b0, b1, b2, a0, a1, a2)


def _highpass(samples: list[float], cutoff_hz: float, q: float, sample_rate: int) -> list[float]:
    w0 = 2.0 * math.pi * cutoff_hz / sample_rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = (1.0 + cos_w0) * 0.5
    b1 = -(1.0 + cos_w0)
    b2 = b0
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return _biquad(samples, b0, b1, b2, a0, a1, a2)


def _bandpass(samples: list[float], centre_hz: float, q: float, sample_rate: int) -> list[float]:
    w0 = 2.0 * math.pi * centre_hz / sample_rate
    cos_w0 = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = alpha
    b1 = 0.0
    b2 = -alpha
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha
    return _biquad(samples, b0, b1, b2, a0, a1, a2)


def _render_float(kind: str, volume: float, sample_rate: int) -> list[float]:
    """生成 [-1, 1] 浮点单声道信号（未量化为 int16）。"""
    spec = _DESIGN[kind]
    total = float(spec["total"])
    n = int(round(total * sample_rate))
    attack = float(spec["attack"])
    release = float(spec["release"])
    chirp = float(spec["chirp"])

    # 1) 电子短音序列：基频 + 少量 2/3 次泛音 + 很轻的上行啁啾，逐音升余弦门控。
    beep = [0.0] * n
    onset = float(spec["onset"])
    for freq, duration in spec["notes"]:
        start = int(round(onset * sample_rate))
        m = int(round(duration * sample_rate))
        stop = min(n, start + m)
        phase = 0.0
        for j in range(stop - start):
            t = j / sample_rate
            u = j / max(1, m - 1)
            # 轻微的上行滑音让音头更“数码/对讲机”，幅度仅约 ±0.5%。
            f = freq * (1.0 + chirp * (u - 0.5))
            phase += 2.0 * math.pi * f / sample_rate
            tone = math.sin(phase) + 0.17 * math.sin(2.0 * phase + 0.35) + 0.055 * math.sin(3.0 * phase + 0.9)
            env_in = min(1.0, t / attack)
            env_in = 0.5 - 0.5 * math.cos(math.pi * env_in)
            remain = (m - 1 - j) / sample_rate
            env_out = min(1.0, remain / release)
            env_out = 0.5 - 0.5 * math.cos(math.pi * env_out)
            beep[start + j] += tone * env_in * env_out
        onset += duration + float(spec["gap"])
    # 电台通带：去掉低频隆隆声与高频刺耳成分。
    beep = _highpass(beep, 300.0, 0.707, sample_rate)
    beep = _lowpass(beep, 3800.0, 0.707, sample_rate)

    # 2) 无线电静噪：固定种子的白噪声经带通（约 700–3400 Hz），归一为 1 单位 RMS。
    rng = random.Random(int(spec["seed"]))
    white = [rng.uniform(-1.0, 1.0) for _ in range(n)]
    noise = _bandpass(white, _NOISE_CENTRE_HZ, _NOISE_Q, sample_rate)
    noise_rms = math.sqrt(sum(x * x for x in noise) / max(1, n))
    if noise_rms <= 0.0:
        noise = [0.0] * n
    else:
        inv_rms = 1.0 / noise_rms
        noise = [x * inv_rms for x in noise]

    # 3) 混合：极轻底噪 + 开键瞬时噪声包络 + 尾音静噪指数衰减。
    tail_start = float(spec["tail_start"])
    tail_tau = float(spec["tail_tau"])
    tail_rms = float(spec["tail_rms"])
    burst_tau = float(spec["burst_tau"])
    burst_rms = float(spec["burst_rms"])
    drive = _DRIVE
    norm_drive = math.tanh(drive)
    mixed: list[float] = []
    for i in range(n):
        t = i / sample_rate
        noise_env = _FLOOR_RMS
        if t >= 0.0:
            noise_env += burst_rms * math.exp(-t / burst_tau)
        if t >= tail_start:
            noise_env += tail_rms * math.exp(-(t - tail_start) / tail_tau)
        x = beep[i] + noise[i] * noise_env
        # 温和软压缩/软限幅：模拟对讲机 AGC 的紧实感，同时保证不产生硬削波。
        mixed.append(math.tanh(drive * x) / norm_drive)

    # 4) 去直流、首尾防爆音淡入淡出，再按安全峰值归一化。
    mean = sum(mixed) / n
    mixed = [x - mean for x in mixed]
    fade_in = max(1, int(round(0.0015 * sample_rate)))
    fade_out = max(1, int(round(0.0070 * sample_rate)))
    for i in range(fade_in):
        mixed[i] *= 0.5 - 0.5 * math.cos(math.pi * i / fade_in)
    for i in range(fade_out):
        mixed[n - 1 - i] *= 0.5 - 0.5 * math.cos(math.pi * i / fade_out)

    peak = max(abs(x) for x in mixed)
    if peak <= 0.0 or volume <= 0.0:
        return [0.0] * n
    scale = (SAFE_PEAK * volume) / peak
    return [x * scale for x in mixed]


def synthesize_samples(kind: str = "open", volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> list[int]:
    """返回提示音的 s16 单声道样本列表（长度 = 时长 × 采样率）。"""
    key = normalize_kind(kind)
    vol = _validate_volume(volume)
    sr = _validate_sample_rate(sample_rate)
    floats = _render_float(key, vol, sr)
    out: list[int] = []
    for x in floats:
        value = int(round(x * 32768.0))
        if value > 32767:
            value = 32767
        elif value < -32768:
            value = -32768
        out.append(value)
    return out


def synthesize_bytes(kind: str = "open", volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> bytes:
    """合成并返回完整 WAV 文件字节（PCM s16le 单声道，不写磁盘）。"""
    samples = synthesize_samples(kind, volume=volume, sample_rate=sample_rate)
    payload = struct.pack("<%dh" % len(samples), *samples)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(payload)
    return buffer.getvalue()


def _atomic_write_bytes(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return path


def write_chime_wav(path: str | os.PathLike[str], kind: str, volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> Path:
    """把提示音写入任意 ``path``（原子替换），返回 ``Path``。"""
    data = synthesize_bytes(kind, volume=volume, sample_rate=sample_rate)
    return _atomic_write_bytes(Path(path), data)


def ensure_chime_files(out_dir: str | os.PathLike[str], volume: float = DEFAULT_VOLUME, sample_rate: int = SAMPLE_RATE) -> dict[str, Path]:
    """确保 ``out_dir`` 下存在最新的 ``radio_open.wav`` 与 ``radio_close.wav``。

    每次调用都会按当前 ``volume`` / ``sample_rate`` 重新合成并以原子替换方式覆盖，
    返回 ``{"open": Path(out_dir/radio_open.wav), "close": Path(out_dir/radio_close.wav)}``。
    """
    vol = _validate_volume(volume)
    sr = _validate_sample_rate(sample_rate)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    for key in ("open", "close"):
        data = synthesize_bytes(key, volume=vol, sample_rate=sr)
        result[key] = _atomic_write_bytes(target / CHIME_FILENAMES[key], data)
    return result
