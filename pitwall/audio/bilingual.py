"""Mixed Chinese/English local speech with automatic script switching.

Chinese runs use the primary zh_CN Piper voice; English runs use a separate
en_US Piper voice so Latin terms (DRS, undercut, Safety Car, names, English
sentences) are actually pronounced in English instead of being mangled by the
Mandarin phonemizer. Pure English avoids Chinese unit rewriting.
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
        self.zh = LocalTTS(config_path, rate, use_sapi_fallback=use_sapi_fallback)
        base = Path(piper_dir) if piper_dir is not None else Path(__file__).resolve().parents[2] / "models" / "piper"
        self._en_default = Path(english_model_path) if english_model_path is not None else base / "en_US-amy-medium.onnx"
        self.en: LocalTTS | None = None
        if self._en_default.exists():
            try:
                self.en = LocalTTS(rate=rate, model_path=self._en_default, use_sapi_fallback=False)
            except Exception:
                self.en = None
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

    def available(self) -> tuple[bool, str]:
        ok, zh_msg = self.zh.available()
        if self.en is not None:
            en_ok, en_msg = self.en.available()
            extra = "英文段：en_US-amy-medium 就绪" if en_ok else f"英文模型不可用（{en_msg}）"
        else:
            extra = "英文模型缺失（英文将回退中文声线）"
        en_path = self._en_default
        # Models added after init: lazily discover on next synthesis.
        if self.en is None and en_path.exists():
            extra = "英文模型已就绪（将在首次使用时加载）"
        return ok, f"{zh_msg}；双语朗读：{extra}"

    def warmup(self) -> None:
        self.zh.synthesize("系统就绪。")
        self._ensure_en()
        if self.en is not None:
            try:
                self.en.synthesize("Engineer online.", clean=False)
            except Exception:
                pass

    def _ensure_en(self) -> LocalTTS | None:
        if self.en is None and self._en_default.exists():
            try:
                self.en = LocalTTS(rate=self._rate, model_path=self._en_default, use_sapi_fallback=False)
            except Exception:
                self.en = None
        if self.en is not None:
            self.en.rate = self._rate
        return self.en

    def synthesize(self, text: str, pitch: float = 0.0, rate: float | None = None, *, out_wav: Any = None, clean: bool = True) -> bytes | Path:
        raw = str(text or "")
        if not raw.strip():
            raise ValueError("文本清理后为空，无法合成语音")
        actual_rate = self._rate if rate is None else _validate_rate(rate)
        en = self._ensure_en()
        with self._lock:
            if not _CJK_RE.search(raw):
                en_ready = False
                if en is not None:
                    ok, _ = en.available()
                    en_ready = bool(ok)
                if en_ready:
                    eng = _expand_acronyms(_english_clean(raw) if clean else raw.strip())
                    if not re.search(r"[A-Za-z0-9]", eng):
                        raise ValueError("文本清理后为空，无法合成语音")
                    wav = self._bytes(en.synthesize(eng, pitch=pitch, rate=actual_rate, clean=False))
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
                # "push。"). Piper produces 0 audio samples for punctuation-only input and
                # SAPI also returns empty audio, which previously failed the whole sentence.
                if not re.search(r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff]", seg):
                    continue
                if lang == "en" and en_ok:
                    eng = _expand_acronyms(seg)
                    wav_i = self._bytes(en.synthesize(eng, pitch=pitch, rate=actual_rate, clean=False))
                else:
                    # `cleaned` was already normalized above; avoid running clean_text twice.
                    wav_i = self._bytes(self.zh.synthesize(seg, pitch=pitch, rate=actual_rate, clean=False))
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
