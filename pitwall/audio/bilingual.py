"""Mixed Chinese/English local speech with automatic script switching and voice profiles.

Chinese runs use the configured Piper Chinese voice; English runs use an English
Piper voice so Latin terms (DRS, undercut, Safety Car) are pronounced in English.
Voice profiles allow a deeper male pit-wall voice (GP style) alongside the
original female voices, with optional semitone pitch offsets and rate scaling.
"""
from __future__ import annotations

import io
import re
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .tts import LocalTTS, TTSError, _validate_rate

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_EN_RUN_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9'’._+\-/]*(?:[ \t]+[A-Za-z0-9][A-Za-z0-9'’._+\-/]*)*",
)
_MARKUP_RE = re.compile(r"[*_`#>]+")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]+")
_ACRONYMS = {
    "DRS": "D R S", "ERS": "E R S", "VSC": "V S C", "ABS": "A B S", "SC": "S C",
    "MGU-K": "M G U K", "MGU-H": "M G U H", "ICE": "I C E", "TC": "T C", "FIA": "F I A",
    "API": "A P I", "ASR": "A S R", "TTS": "T T S", "PTT": "P T T", "UDP": "U D P",
    "AI": "A I", "GP": "G P", "F1": "F one", "F2": "F two", "F3": "F three",
}
_ACRONYM_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(re.escape(k) for k in sorted(_ACRONYMS, key=len, reverse=True)) + r")(?![A-Za-z0-9])")

# Male voice model filenames (downloaded by tools/download_models.py into models/piper/)
ZH_MALE_MODEL = "zh_CN-chaowen-medium.onnx"
EN_MALE_MODEL = "en_GB-northern_english_male-medium.onnx"

# Voice profile presets. Pitch is in semitones; rate_mult scales user tts_rate.
VOICE_PROFILES: dict[str, dict[str, Any]] = {
    "auto": {
        "label": "自动跟随对话风格",
    },
    "female_default": {
        "label": "原版女声（huayan + amy）",
        "zh_model": "zh_CN-huayan-medium.onnx",
        "en_model": "en_US-amy-medium.onnx",
        "zh_pitch": 0.0, "en_pitch": 0.0, "en_fallback_pitch": 0.0, "rate_mult": 1.0,
    },
    "gp_baritone": {
        "label": "GP 风低沉男声（中文男声 + 英式男声）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Calibrated against measured GP F0 (126.5 Hz): chaowen -2.8 semitones -> ~134 Hz baritone,
        # northern_english_male natural pitch is already ~119 Hz baritone (en_pitch=0).
        "zh_pitch": -2.8, "en_pitch": 0.0, "en_fallback_pitch": -2.5, "rate_mult": 1.05,
    },
    "male_clear": {
        "label": "清爽男声（中文男声 + 英式男声原调）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        "zh_pitch": 0.0, "en_pitch": 0.0, "en_fallback_pitch": 0.0, "rate_mult": 1.0,
    },
    # Generic Piper male voices tuned from measured speaking pitch/rate; never voice clones.
    "marcus_warm": {
        "label": "Marcus 风温厚男声（通用男中音调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Marcus F0 median ~129 Hz, brisk median ~3.32 words/s.
        "zh_pitch": -2.8, "en_pitch": 0.0, "en_fallback_pitch": -2.5, "rate_mult": 1.04,
    },
    "bono_warm": {
        "label": "Bono 风暖心男声（通用男声调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Bono 2025 F0 median ~132 Hz, median ~2.96 words/s, fast short replies.
        "zh_pitch": -2.8, "en_pitch": 0.0, "en_fallback_pitch": -2.5, "rate_mult": 0.99,
    },
    "adami_steady": {
        "label": "Adami 风低沉稳速男声（通用男中音调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Adami F0 median ~127 Hz, slower median ~2.96 words/s.
        "zh_pitch": -2.9, "en_pitch": 0.0, "en_fallback_pitch": -2.5, "rate_mult": 0.98,
    },
    "bozzi_clear": {
        "label": "Bozzi 风清亮男声（通用男声调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Bozzi F0 median ~148 Hz (brighter, stable), median ~3.05 words/s.
        "zh_pitch": -1.1, "en_pitch": 0.0, "en_fallback_pitch": -1.0, "rate_mult": 1.02,
    },
    "santi_steady": {
        "label": "Santi 风沉稳男声（通用男声调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Santi 2026 post-Barcelona automatic F0 estimate ~154 Hz, median ~3.26 words/s.
        "zh_pitch": -1.4, "en_pitch": 0.0, "en_fallback_pitch": -1.2, "rate_mult": 1.02,
    },
    "will_bright": {
        "label": "Will 风清亮英式男声（通用男声调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Will Joseph 2026 clean-set F0 median ~140.4 Hz, pace ~3.53 words/s.
        "zh_pitch": -1.6, "en_pitch": 0.0, "en_fallback_pitch": -1.2, "rate_mult": 1.04,
    },
    "tom_calm": {
        "label": "Tom 风低沉稳重男声（通用男中音调音）",
        "zh_model": ZH_MALE_MODEL,
        "en_model": EN_MALE_MODEL,
        # Measured Tom Stallard 2026 clean-set F0 median ~128.5 Hz, pace ~3.61 words/s.
        "zh_pitch": -2.5, "en_pitch": 0.0, "en_fallback_pitch": -2.2, "rate_mult": 1.0,
    },
}

VALID_VOICE_PROFILES = set(VOICE_PROFILES.keys())


def _english_clean(text: str) -> str:
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = _URL_RE.sub(" ", t)
    t = _EMOJI_RE.sub(" ", t)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"</?[A-Za-z][^>]*>", " ", t)
    t = _MARKUP_RE.sub("", t)
    t = re.sub(r"(?m)^\s*(?:[-+•]|\d+[.)])\s+", "", t)
    t = t.replace("\r", "\n")
    t = re.sub(r"\n+", ". ", t)
    t = t.replace("→", " to ").replace("⇒", " to ").replace("≈", " about ").replace("±", " plus or minus ")
    t = t.replace("°C", " degrees Celsius").replace("°c", " degrees Celsius").replace("℃", " degrees Celsius")
    t = t.replace("%", " percent").replace("&", " and ").replace("×", " times ").replace("÷", " divided by ")
    t = t.replace("km/h", " kilometers per hour").replace("kmh", " kilometers per hour")
    t = re.sub(r"\s+", " ", t)
    return t.strip(" ,;")


def _expand_acronyms(text: str) -> str:
    return _ACRONYM_RE.sub(lambda m: _ACRONYMS[m.group(1)], text)


def split_language_runs(text: str) -> list[tuple[str, str]]:
    """Split into [('zh'|'en', text), ...], preserving order."""
    runs: list[tuple[str, str]] = []
    pos = 0
    for m in _EN_RUN_RE.finditer(text):
        if m.start() > pos:
            part = text[pos:m.start()]
            if part.strip():
                runs.append(("zh", part.strip()))
        runs.append(("en", m.group(0).strip()))
        pos = m.end()
    if pos < len(text):
        tail = text[pos:].strip()
        if tail:
            runs.append(("zh", tail))
    return [(lang, s) for lang, s in runs if s]


def _decode_wav(wav: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav), "rb") as wf:
        ch, sw, sr = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    if sw != 2:
        raise TTSError("不支持 TTS 非 16-bit WAV")
    arr = np.frombuffer(raw, dtype="<i2").astype(np.int16)
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return arr, sr


def _resample_pcm(arr: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or arr.size == 0:
        return arr
    n = max(1, int(round(arr.size * dst / src)))
    x = np.linspace(0, arr.size - 1, n)
    return np.interp(x, np.arange(arr.size), arr.astype(np.float32)).astype(np.int16)


def _join_wavs(clips: list[tuple[np.ndarray, int]], gap_ms: float = 45.0) -> bytes:
    if not clips:
        raise TTSError("混读没有可合成的片段")
    sr = clips[0][1]
    parts: list[np.ndarray] = []
    gap = np.zeros(int(sr * gap_ms / 1000), dtype=np.int16)
    for i, (arr, csr) in enumerate(clips):
        res = _resample_pcm(arr, csr, sr)
        if i:
            parts.append(gap)
        parts.append(res)
    pcm = np.concatenate(parts).astype("<i2", copy=False).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(pcm)
    return buf.getvalue()


class BilingualLocalTTS:
    """Drop-in for LocalTTS used by AudioEngine; keeps Chinese voice primary."""
    def __init__(self, config_path: Any = None, rate: float = 1.0, *, english_model_path: str | Path | None = None,
                 use_sapi_fallback: bool = True, piper_dir: str | Path | None = None) -> None:
        self.rate = rate
        base = Path(piper_dir) if piper_dir is not None else Path(__file__).resolve().parents[2] / "models" / "piper"
        self._base_dir = base
        self._use_sapi_fallback = bool(use_sapi_fallback)
        self.zh = LocalTTS(config_path, rate, model_path=(base / "zh_CN-huayan-medium.onnx") if (base / "zh_CN-huayan-medium.onnx").exists() else None, use_sapi_fallback=use_sapi_fallback)
        self._en_default = Path(english_model_path) if english_model_path is not None else base / "en_US-amy-medium.onnx"
        self.en: LocalTTS | None = None
        if self._en_default.exists():
            try:
                self.en = LocalTTS(rate=rate, model_path=self._en_default, use_sapi_fallback=False)
            except Exception:
                self.en = None
        self.profile_id = "female_default"
        self._zh_cache: dict[str, LocalTTS] = {}
        self._en_cache: dict[str, LocalTTS] = {}
        self._lock = threading.RLock()
        self.last_backend: str | None = None
        self.last_error: str | None = None

    @property
    def rate(self) -> float:
        return self._rate

    @rate.setter
    def rate(self, value: float) -> None:
        v = _validate_rate(value)
        self._rate = v
        zh = getattr(self, "zh", None)
        if zh is not None:
            zh.rate = v
        en = getattr(self, "en", None)
        if en is not None:
            en.rate = v
        for cache in (getattr(self, "_zh_cache", None), getattr(self, "_en_cache", None)):
            for eng in (cache or {}).values():
                eng.rate = v

    def apply_profile(self, profile_id: str | None) -> None:
        pid = str(profile_id or "").strip()
        self.profile_id = pid if pid in VOICE_PROFILES and pid != "auto" else "female_default"

    def current_profile_meta(self) -> dict[str, Any]:
        return VOICE_PROFILES.get(self.profile_id, VOICE_PROFILES["female_default"])

    def available(self) -> tuple[bool, str]:
        zh_eng, _ = self._zh_engine(self.current_profile_meta())
        en_eng, _ = self._en_engine(self.current_profile_meta())
        ok, zh_msg = zh_eng.available()
        prof_label = self.current_profile_meta().get("label", self.profile_id)
        if en_eng is not None:
            en_ok, en_msg = en_eng.available()
            extra = f"英文段：{en_eng.model_path.name if en_eng.model_path else 'amy'} " + ("就绪" if en_ok else f"不可用（{en_msg}）")
        else:
            extra = "英文模型缺失（英文将回退中文声线）"
        return ok, f"[{prof_label}] {zh_msg}；双语朗读：{extra}"

    def warmup(self) -> None:
        zh_eng, _ = self._zh_engine(self.current_profile_meta())
        zh_eng.synthesize("系统就绪。")
        en_eng, _ = self._en_engine(self.current_profile_meta())
        if en_eng is not None:
            try:
                en_eng.synthesize("Engineer online.", clean=False)
            except Exception:
                pass

    def _zh_engine(self, prof: dict[str, Any]) -> tuple[LocalTTS, float]:
        fname = str(prof.get("zh_model") or "zh_CN-huayan-medium.onnx")
        pitch_off = float(prof.get("zh_pitch", 0.0))
        if fname == "zh_CN-huayan-medium.onnx" or fname == "default":
            return self.zh, pitch_off
        if fname in self._zh_cache:
            eng = self._zh_cache[fname]
            eng.rate = self._rate
            return eng, pitch_off
        model_file = self._base_dir / fname
        if model_file.exists():
            try:
                eng = LocalTTS(rate=self._rate, model_path=model_file, use_sapi_fallback=self._use_sapi_fallback)
                self._zh_cache[fname] = eng
                return eng, pitch_off
            except Exception:
                pass
        # Graceful fallback to default Chinese voice with slight pitch lowering
        return self.zh, pitch_off - 1.5

    def _en_engine(self, prof: dict[str, Any]) -> tuple[LocalTTS | None, float]:
        fname = str(prof.get("en_model") or "en_US-amy-medium.onnx")
        pitch_off = float(prof.get("en_pitch", 0.0))
        if fname in ("en_US-amy-medium.onnx", "default"):
            eng = self._ensure_en()
            return eng, pitch_off
        if fname in self._en_cache:
            eng = self._en_cache[fname]
            eng.rate = self._rate
            return eng, pitch_off
        model_file = self._base_dir / fname
        if model_file.exists():
            try:
                eng = LocalTTS(rate=self._rate, model_path=model_file, use_sapi_fallback=False)
                self._en_cache[fname] = eng
                return eng, pitch_off
            except Exception:
                pass
        # Fallback to default English voice with deeper pitch offset so it sounds less high
        eng = self._ensure_en()
        return eng, float(prof.get("en_fallback_pitch", 0.0))

    def _ensure_en(self) -> LocalTTS | None:
        if self.en is None and self._en_default.exists():
            try:
                self.en = LocalTTS(rate=self._rate, model_path=self._en_default, use_sapi_fallback=False)
            except Exception:
                self.en = None
        if self.en is not None:
            self.en.rate = self._rate
        return self.en

    def synthesize(self, text: str, pitch: float = 0.0, rate: float | None = None, *,
                   out_wav: Any = None, clean: bool = True, profile: str | None = None) -> bytes | Path:
        raw = str(text or "")
        if not raw.strip():
            raise ValueError("文本清理后为空，无法合成语音")
        pid = str(profile or self.profile_id).strip()
        if pid not in VOICE_PROFILES or pid == "auto":
            pid = "female_default"
        prof = VOICE_PROFILES[pid]
        base_rate = self._rate if rate is None else _validate_rate(rate)
        actual_rate = _validate_rate(min(1.8, max(0.6, base_rate * float(prof.get("rate_mult", 1.0)))))
        with self._lock:
            en, en_pitch_off = self._en_engine(prof)
            en_pitch = max(-6.0, min(6.0, float(pitch) + float(en_pitch_off)))
            zh_eng, zh_pitch_off = self._zh_engine(prof)
            zh_pitch = max(-6.0, min(6.0, float(pitch) + float(zh_pitch_off)))
            if not _CJK_RE.search(raw):
                en_ready = bool(en is not None and en.available()[0])
                if en_ready and en is not None:
                    eng = _expand_acronyms(_english_clean(raw) if clean else raw.strip())
                    if not re.search(r"[A-Za-z0-9]", eng):
                        raise ValueError("文本清理后为空，无法合成语音")
                    wav = self._bytes(en.synthesize(eng, pitch=en_pitch, rate=actual_rate, clean=False))
                    self.last_backend = "bilingual-en-piper"
                    self.last_error = None
                    return self._finish(wav, out_wav)
            # Mixed text: use the normal Markdown/unit cleaner, then route runs.
            from .tts import clean_text
            cleaned = clean_text(raw) if clean else raw.strip()
            if not cleaned:
                raise ValueError("文本清理后为空，无法合成语音")
            runs = split_language_runs(cleaned)
            clips: list[tuple[np.ndarray, int]] = []
            en_ok = bool(en is not None and en.available()[0])
            for lang, seg in runs:
                # Skip pure-punctuation runs (e.g. trailing '。' after an English term like
                # "push。"). Piper returns empty audio on punctuation-only input.
                if not re.search(r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff]", seg):
                    continue
                if lang == "en" and en_ok and en is not None:
                    eng = _expand_acronyms(seg)
                    wav_i = self._bytes(en.synthesize(eng, pitch=en_pitch, rate=actual_rate, clean=False))
                else:
                    # `cleaned` was already normalized above; avoid running clean_text twice.
                    wav_i = self._bytes(zh_eng.synthesize(seg, pitch=zh_pitch, rate=actual_rate, clean=False))
                try:
                    arr, sr = _decode_wav(wav_i)
                    if arr.size:
                        clips.append((arr, sr))
                except Exception:
                    continue
            if not clips:
                raise TTSError("中英混读未生成有效音频")
            wav = _join_wavs(clips)
            self.last_backend = "bilingual-piper" if en_ok else "zh-piper-fallback"
            self.last_error = None if en_ok else "英文模型不可用，英文段回退中文声线"
            return self._finish(wav, out_wav)

    @staticmethod
    def _bytes(value: Any) -> bytes:
        if isinstance(value, (bytes, bytearray)):
            return bytes(value)
        return Path(value).read_bytes()

    @staticmethod
    def _finish(wav: bytes, out_wav: Any) -> bytes | Path:
        if out_wav is not None:
            p = Path(out_wav); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(wav); return p
        return wav

    @staticmethod
    def clean_text(text: str) -> str:
        from .tts import clean_text
        return clean_text(text)
