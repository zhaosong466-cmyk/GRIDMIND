"""Workspace-local custom branding and radio-cue imports."""
from __future__ import annotations

import io
import os
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from .config import CUSTOM_AUDIO_DIR, CUSTOM_BRANDING_DIR

AUDIO_SLOTS = {"radio_open": "按下发话提示音", "radio_close": "松开按键尾音", "telemetry_online": "遥测上线提示音"}
BRANDING_SLOTS = {"logo": "品牌徽标", "avatar": "工程师头像", "background": "赛控台背景"}
MAX_AUDIO_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_AUDIO_SECONDS = 10.0
MAX_IMAGE_PIXELS = 40_000_000


class AssetError(ValueError):
    pass


def detect_image_mime(data: bytes) -> str:
    if not data: raise AssetError("图片为空")
    if len(data) > MAX_IMAGE_BYTES: raise AssetError("单张图片超过 20 MB")
    try:
        old = Image.MAX_IMAGE_PIXELS
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        try:
            with Image.open(io.BytesIO(data)) as im:
                if im.width * im.height > MAX_IMAGE_PIXELS: raise AssetError("图片像素数量过大")
                im.verify()
                fmt = (im.format or "").upper()
        finally:
            Image.MAX_IMAGE_PIXELS = old
    except AssetError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AssetError("不是可识别的 PNG/JPG/WebP 截图") from exc
    mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}.get(fmt)
    if not mime: raise AssetError("截图仅支持 PNG/JPG/WebP")
    return mime


def decode_audio_to_wav(data: bytes) -> bytes:
    if not data:
        raise AssetError("音频文件为空")
    if len(data) > MAX_AUDIO_BYTES:
        raise AssetError("音频文件超过 20 MB")
    try:
        import av
        with av.open(io.BytesIO(data), mode="r") as container:
            if not container.streams.audio:
                raise AssetError("文件中没有可解码的音轨")
            stream = container.streams.audio[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
            chunks: list[bytes] = []
            total = 0
            max_samples = int(48000 * MAX_AUDIO_SECONDS)
            def collect(frames: Any) -> None:
                nonlocal total
                if not isinstance(frames, list):
                    frames = [frames]
                for fr in frames:
                    if fr is None:
                        continue
                    arr = fr.to_ndarray()
                    raw = np.asarray(arr).astype("<i2", copy=False).reshape(-1).tobytes()
                    need = max_samples * 2 - total
                    if need <= 0:
                        break
                    raw = raw[:need]
                    chunks.append(raw); total += len(raw)
            for frame in container.decode(stream):
                collect(resampler.resample(frame))
                if total >= max_samples * 2:
                    break
            collect(resampler.resample(None))
    except AssetError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AssetError(f"音频解码失败（支持 MP3/WAV/OGG/M4A/AAC/FLAC 等）：{type(exc).__name__}") from exc
    raw = b"".join(chunks)
    if len(raw) < 480:  # < 5 ms
        raise AssetError("音频过短或没有声音")
    # Remove trailing bytes that are not whole samples.
    raw = raw[: len(raw) - (len(raw) % 2)]
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32)
    peak = float(np.max(np.abs(samples))) if samples.size else 0.0
    if peak < 8:
        raise AssetError("音频几乎无声，已拒绝导入")
    # Peak-normalise politely to -2 dBFS, preserving the player's waveform shape.
    gain = min(0.7943 * 32767.0 / peak, 16.0)
    out = np.clip(samples * gain, -32767, 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(48000); wf.writeframes(out)
    return buf.getvalue()


def normalize_image(data: bytes, slot: str) -> tuple[bytes, str, str]:
    if not data:
        raise AssetError("图片为空")
    if len(data) > MAX_IMAGE_BYTES:
        raise AssetError("图片超过 15 MB")
    old_limit = Image.MAX_IMAGE_PIXELS
    try:
        Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_IMAGE_PIXELS:
                raise AssetError("图片像素数量过大")
            if slot == "background":
                out = ImageOps.exif_transpose(im).convert("RGB")
                out.thumbnail((2200, 1400), Image.Resampling.LANCZOS)
                buf = io.BytesIO(); out.save(buf, "JPEG", quality=88, optimize=True)
                return buf.getvalue(), "jpg", "image/jpeg"
            out = ImageOps.exif_transpose(im).convert("RGBA")
            out.thumbnail((768, 768), Image.Resampling.LANCZOS)
            buf = io.BytesIO(); out.save(buf, "PNG", optimize=True)
            return buf.getvalue(), "png", "image/png"
    except AssetError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise AssetError(f"无法读取图片（支持 PNG/JPG/WebP）：{exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit


def custom_audio_path(slot: str) -> Path | None:
    return CUSTOM_AUDIO_DIR / f"{slot}.wav" if slot in AUDIO_SLOTS else None


def save_audio_slot(slot: str, data: bytes) -> str:
    if slot not in AUDIO_SLOTS:
        raise AssetError("未知提示音场景")
    wav_bytes = decode_audio_to_wav(data)
    target = CUSTOM_AUDIO_DIR / f"{slot}.wav"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(wav_bytes); os.replace(tmp, target)
    return target.name


def save_branding_slot(slot: str, data: bytes) -> str:
    if slot not in BRANDING_SLOTS:
        raise AssetError("未知界面素材槽位")
    normalized, ext, _ = normalize_image(data, slot)
    target = CUSTOM_BRANDING_DIR / f"{slot}.{ext}"
    target.parent.mkdir(parents=True, exist_ok=True)
    for old in CUSTOM_BRANDING_DIR.glob(f"{slot}.*"):
        if old != target: old.unlink(missing_ok=True)
    tmp = target.with_suffix(f".{ext}.tmp"); tmp.write_bytes(normalized); os.replace(tmp, target)
    return target.name


def branding_state(config: Any) -> dict[str, Any]:
    mapping = config.get("custom_branding") if isinstance(config.get("custom_branding"), dict) else {}
    cues = config.get("custom_cues") if isinstance(config.get("custom_cues"), dict) else {}
    out: dict[str, Any] = {"branding": {}, "cues": {}}
    for slot in BRANDING_SLOTS:
        fname = mapping.get(slot)
        p = CUSTOM_BRANDING_DIR / str(fname) if fname else None
        out["branding"][slot] = {"custom": bool(p and p.exists()), "url": f"/custom-assets/{slot}?v={int(p.stat().st_mtime)}" if p and p.exists() else None}
    for slot in AUDIO_SLOTS:
        fname = cues.get(slot)
        p = CUSTOM_AUDIO_DIR / str(fname) if fname else None
        out["cues"][slot] = {"custom": bool(p and p.exists()), "label": AUDIO_SLOTS[slot]}
    return out
