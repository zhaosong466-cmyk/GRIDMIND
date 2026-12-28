"""GRIDMIND 本地语音识别封装（faster-whisper，CPU int8，懒加载，不联网、不自动下载）。

设计目标：按键说话松开后尽快得到短句文本；模型只在第一次真正识别时加载，导入本模块不导入
faster-whisper / numpy，也不加载任何模型权重。模型缺失、目录不完整或依赖缺失时
``available()`` 返回 ``(False, 原因)``，识别时抛 ``ASRUnavailableError``（均为清晰中文说明）。

模型解析（全部离线）
--------------------
``model_dir`` 可为（默认 ``<工程根>/models/whisper``）：

* 已下载好的 CTranslate2 模型目录（含 ``model.bin``、``config.json``、``tokenizer.json``、
  ``vocabulary.txt`` 或 ``vocabulary.json``）；
* 其上一级目录（如 ``models/whisper`` 下有 ``small/`` 或
  ``models--Systran--faster-whisper-small/snapshots/<rev>/`` 等 Hugging Face 缓存布局）；
* 一个裸模型名（如 ``"small"``）仅在 ``models/whisper`` 下查找同名本地目录。

任何情况下都不会调用下载接口（``local_files_only=True``）；模型文件由应用的下载/安装步骤准备。

公开接口
--------
``class LocalASR(model_dir=None, compute_type='int8', language='auto', device='cpu', cloud_config=None, *, beam_size=2, cpu_threads=0, initial_prompt=None)``
    * ``model_dir``：见上；``None`` 使用默认目录。
    * ``compute_type``：传给 faster-whisper/CTranslate2，默认 ``"int8"``。
    * ``language``：默认 ``"auto"``（自动检测并保留原语言、不翻译）；可显式指定 ``zh`` / ``en``。
    * ``device``：默认 ``"cpu"``；也可 ``"cuda"`` 等（需对应运行库）。
    * ``cloud_config``：仅原样保存（``self.cloud_config``），**本模块不实现、不调用任何云端/网络
      识别**；云端回退（如需要）由上层根据可用性状态自行实现。
    * ``beam_size``：默认 2（速度优先，可设 1 更快）。
    * ``cpu_threads``：0 表示交给 CTranslate2 自动选择。
    * ``initial_prompt``：可选领域提示词（例如赛车术语），默认 None。提示词只用于引导解码；
      若模型在静音/噪声上把提示词复述成“识别结果”，会被 ``_is_prompt_echo`` 丢弃，
      不会作为玩家语音文本返回。应用运行时（AudioEngine）不再传入初始提示词。

    ``available() -> tuple[bool, str]``
        不加载模型权重；检查本地依赖、定位模型目录并确认文件完整，返回状态与说明。
    ``load() -> None`` / ``is_loaded``
        显式预加载（供后台预热）；失败抛 ``ASRUnavailableError``。``is_loaded`` 为 bool 属性。
    ``resolve_model_dir() -> pathlib.Path``
        返回解析到的本地模型目录；找不到/不完整抛 ``ASRUnavailableError``。
    ``transcribe_pcm16(pcm_bytes, sample_rate=16000, language=None) -> str``
        输入单声道 signed 16-bit little-endian PCM 字节；非 16 kHz 自动重采样到 16 kHz。
        空音频直接返回 ``""``（不加载模型）。``language=None`` 用实例语言；``"auto"``/None 自动检测。
    ``transcribe_samples(samples, sample_rate=16000, language=None) -> str``
        输入 numpy 一维 float32（[-1, 1]）或 int16 波形，或 ``(frames, channels)`` 二维数组
        （通道取平均）；非 16 kHz 自动重采样。空数组返回 ``""``。
    ``transcribe_file(path, language=None) -> str``
        识别音频文件；16-bit PCM WAV 用标准库读取后走 ``transcribe_samples``，其它格式/位深交给
        faster-whisper 的音频解码器（PyAV）。文件不存在抛 ``FileNotFoundError``，空文件返回 ``""``。
    ``normalize_language(language) -> str | None``（模块级）
        规范化语言代码：``"auto"``/``""``/None -> None；``zh-CN``/``zh_CN``/``cmn`` -> ``"zh"`` 等。

识别参数固定为速度/短句优先：``beam_size=2``（可配 1）、``vad_filter=False``（录制端已切分）、
``condition_on_previous_text=False``、``without_timestamps=True``、``temperature=0.0``。
返回文本为各片段拼接后的纯文本并去除首尾空白；不保存原始录音，不做磁盘缓存。

异常层次：``ASRError(RuntimeError)`` -> ``ASRUnavailableError(ASRError)``。
线程安全：加载由锁保护；同一实例的推理串行执行（faster-whisper 模型对象非并发安全）。
"""

from __future__ import annotations

import os
import re
import threading
import time
import wave
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Final

__all__ = [
    "ASRError",
    "ASRUnavailableError",
    "DEFAULT_WHISPER_DIR",
    "LocalASR",
    "TARGET_SAMPLE_RATE",
    "normalize_language",
    "resolve_model_dir",
]

DEFAULT_WHISPER_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "models" / "whisper"
TARGET_SAMPLE_RATE: Final[int] = 16000

#: 本地模型目录必须具备的文件（model.bin/config.json/tokenizer.json + 任一词表）。
_REQUIRED_MODEL_FILES: Final[tuple[str, ...]] = ("model.bin", "config.json", "tokenizer.json")
_VOCAB_FILES: Final[tuple[str, ...]] = ("vocabulary.txt", "vocabulary.json")

#: 若一个目录下有多个模型，按此优先级挑选（small 为默认目标）。
_MODEL_PREFERENCE: Final[tuple[str, ...]] = (
    "faster-whisper-small",
    "small",
    "base",
    "tiny",
    "medium",
    "large-v3",
    "large-v2",
    "large-v1",
    "distil-large-v3",
    "distil-medium.en",
    "distil-small.en",
)


class ASRError(RuntimeError):
    """本地 ASR 运行时错误（推理失败等）。"""


class ASRUnavailableError(ASRError):
    """本地 ASR 不可用：依赖缺失、模型缺失或不完整、模型加载失败。"""


# ---------------------------------------------------------------------------
# 依赖与模型解析（均不联网）
# ---------------------------------------------------------------------------

_DEP_LOCK = threading.Lock()
_DEP_STATUS: tuple[bool, str] | None = None


def _dependency_status() -> tuple[bool, str]:
    """导入 faster_whisper 与 numpy（不加载模型），进程级缓存结果。"""
    global _DEP_STATUS
    if _DEP_STATUS is not None:
        return _DEP_STATUS
    with _DEP_LOCK:
        if _DEP_STATUS is None:
            try:
                import faster_whisper  # noqa: F401  (仅检查可导入性)
                import numpy  # noqa: F401
            except Exception as exc:  # ImportError / DLL OSError 等
                _DEP_STATUS = (
                    False,
                    f"缺少本地 ASR 依赖（faster-whisper / numpy）：{type(exc).__name__}: {exc}",
                )
            else:
                version = getattr(faster_whisper, "__version__", "unknown")
                _DEP_STATUS = (True, f"faster-whisper {version}")
    return _DEP_STATUS


def _import_numpy():
    try:
        import numpy as np
    except Exception as exc:
        raise ASRUnavailableError(f"缺少 numpy，无法处理音频样本：{type(exc).__name__}: {exc}") from exc
    return np


def normalize_language(language: str | None) -> str | None:
    """规范化识别语言；``None`` / ``""`` / ``"auto"`` 表示自动检测（返回 None）。"""
    if language is None:
        return None
    if not isinstance(language, str):
        raise TypeError(f"language 必须是字符串或 None，收到 {type(language).__name__}")
    value = language.strip().lower().replace("_", "-")
    if value in {"", "auto", "none", "detect", "automatic"}:
        return None
    aliases = {
        "zh-cn": "zh",
        "zh-tw": "zh",
        "zh-hans": "zh",
        "zh-hant": "zh",
        "zh-hk": "zh",
        "cmn": "zh",
        "chinese": "zh",
        "mandarin": "zh",
        "en-us": "en",
        "en-gb": "en",
        "english": "en",
        "jp": "ja",
        "japanese": "ja",
    }
    if value in aliases:
        return aliases[value]
    if "-" in value:
        head = value.split("-", 1)[0]
        if len(head) in (2, 3) and head.isalpha():
            return head
    return value


def _compact_for_echo(text: str) -> str:
    """保留字母、数字与汉字并统一小写，忽略标点与空格，便于检测提示词回声。"""
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def _is_prompt_echo(text: str, prompt: str | None) -> bool:
    """检测 Whisper 在静音/低噪声音频上把 initial_prompt 复述成转写的幻觉。

    例如领域提示词含有“车手用简体中文提问”，静音 0.28 秒就可能被识别成这句话。
    只有与提示词存在至少 9 个连续字符（忽略标点空格）的相同片段才算回声；
    这样能识别整句复述及带少量噪声前缀的变体，又不会误伤只说了
    “undercut 还是 overcut”“用简体中文提问可以吗”之类正常短句的车手。
    """
    if not prompt or not text:
        return False
    heard = _compact_for_echo(text)
    source = _compact_for_echo(prompt)
    if len(heard) < 9 or len(source) < 9:
        return False
    match = SequenceMatcher(None, heard, source, autojunk=False).find_longest_match(0, len(heard), 0, len(source))
    return match.size >= 9


def _file_ready(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _incomplete_reason(model_dir: Path) -> str | None:
    """模型目录不完整时返回原因，完整时返回 None。"""
    missing: list[str] = []
    empty: list[str] = []
    for name in _REQUIRED_MODEL_FILES:
        target = model_dir / name
        if not target.is_file():
            missing.append(name)
        elif not _file_ready(target):
            empty.append(name)
    if not any(_file_ready(model_dir / name) for name in _VOCAB_FILES):
        missing.append("vocabulary.txt（或 vocabulary.json）")
    if not missing and not empty:
        return None
    parts: list[str] = []
    if missing:
        parts.append("缺少 " + "、".join(missing))
    if empty:
        parts.append("文件为空（可能下载未完成）" + "、".join(empty))
    return "模型目录不完整：" + "，".join(parts)


def _model_preference_key(path: Path) -> tuple[int, int, str]:
    """越小越优先：先按已知模型名优先级，再浅层优先、字典序。"""
    lower_parts = [part.lower() for part in path.parts]
    best = len(_MODEL_PREFERENCE) + 1
    for index, name in enumerate(_MODEL_PREFERENCE):
        if any(name in part for part in lower_parts):
            best = min(best, index)
    return (best, len(path.parts), str(path).lower())


def _candidate_model_dirs(root: Path) -> list[Path]:
    """在 root 下有限深度查找含 model.bin 的目录（不跟随目录符号链接，不联网）。"""
    found: list[Path] = []

    def _walk(directory: Path, depth: int) -> None:
        if depth > 5:
            return
        if (directory / "model.bin").is_file():
            found.append(directory)
            return
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
                if entry.name.startswith(".") or entry.name == "__pycache__":
                    continue
            except OSError:
                continue
            _walk(entry, depth + 1)

    _walk(root, 0)
    # 去重并排序
    unique = {str(p): p for p in found}
    return sorted(unique.values(), key=_model_preference_key)


def _resolve_model_path(model_dir: str | os.PathLike[str] | None) -> Path:
    raw = str(model_dir).strip() if model_dir is not None else ""
    if not raw:
        root = DEFAULT_WHISPER_DIR
        candidates = _candidate_model_dirs(root) if root.is_dir() else []
        if not candidates:
            raise ASRUnavailableError(
                f"未找到本地 faster-whisper 模型：{root}（需包含 model.bin、config.json、tokenizer.json、词表文件）。"
                "本模块不会自动联网下载，请由安装流程准备模型。"
            )
        return candidates[0]

    expanded = os.path.expandvars(os.path.expanduser(raw))
    root = Path(expanded)
    # 裸模型名（如 "small"）只在工程默认模型目录内查找。
    looks_like_bare_name = not any(sep in raw for sep in ("/", "\\")) and not Path(raw).is_absolute()
    if looks_like_bare_name and not root.exists():
        local_named = DEFAULT_WHISPER_DIR / raw
        if local_named.is_dir():
            root = local_named
        else:
            raise ASRUnavailableError(
                f"本地 faster-whisper 模型不存在：{root}（也检查了 {local_named}）。"
                "本模块不会自动联网下载；请把模型目录（如 small）放到 models/whisper 下，或传入实际模型目录路径。"
            )
    if root.is_file():
        if root.name == "model.bin":
            root = root.parent
        else:
            raise ASRUnavailableError(f"model_dir 应为模型目录而非单个文件：{root}")
    if not root.exists():
        raise ASRUnavailableError(
            f"本地 faster-whisper 模型目录不存在：{root}。本模块不会自动联网下载；"
            "请由安装流程准备模型（如 faster-whisper small）后重试。"
        )
    if not root.is_dir():
        raise ASRUnavailableError(f"本地 faster-whisper 模型路径不是目录：{root}")
    if (root / "model.bin").is_file():
        reason = _incomplete_reason(root)
        if reason is not None:
            raise ASRUnavailableError(f"本地 faster-whisper 模型不可用（{root}）：{reason}。模型可能仍在下载，本模块不会自动联网补全。")
        return root
    candidates = _candidate_model_dirs(root)
    if not candidates:
        raise ASRUnavailableError(
            f"目录中未找到 faster-whisper 模型（需要含 model.bin 的模型目录）：{root}。本模块不会自动联网下载。"
        )
    for candidate in candidates:
        if _incomplete_reason(candidate) is None:
            return candidate
    incomplete = candidates[0]
    reason = _incomplete_reason(incomplete) or "未知原因"
    raise ASRUnavailableError(f"本地 faster-whisper 模型不可用（{incomplete}）：{reason}。模型可能仍在下载，本模块不会自动联网补全。")


def resolve_model_dir(model_dir: str | os.PathLike[str] | None = None) -> Path:
    """定位并校验本地 faster-whisper 模型目录（不下载、不加载权重）。

    返回完整可用的模型目录 ``Path``；若无模型/不完整抛 ``ASRUnavailableError``。
    """
    return _resolve_model_path(model_dir)


def _resample_to_16k(samples: Any, sample_rate: int) -> Any:
    """把一维 float32 波形重采样到 16 kHz。48k 用盒式平均抗混叠，其余用抗混叠+线性插值。"""
    np = _import_numpy()
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int):
        raise ValueError(f"sample_rate 必须是整数，收到 {sample_rate!r}")
    if sample_rate <= 0:
        raise ValueError(f"sample_rate 必须为正整数，收到 {sample_rate!r}")
    values = np.ascontiguousarray(samples, dtype=np.float32)
    if values.ndim != 1:
        raise ValueError("_resample_to_16k 仅接受一维波形")
    if values.size == 0 or sample_rate == TARGET_SAMPLE_RATE:
        return values
    if sample_rate > TARGET_SAMPLE_RATE and sample_rate % TARGET_SAMPLE_RATE == 0:
        factor = sample_rate // TARGET_SAMPLE_RATE
        if values.size % factor:
            pad = factor - (values.size % factor)
            values = np.pad(values, (0, pad), mode="constant")
        return np.ascontiguousarray(values.reshape(-1, factor).mean(axis=1, dtype=np.float32))
    if sample_rate > TARGET_SAMPLE_RATE:
        width = int(sample_rate // TARGET_SAMPLE_RATE)
        if width > 1 and values.size >= width:
            kernel = np.full(width, 1.0 / width, dtype=np.float32)
            values = np.convolve(values, kernel, mode="same").astype(np.float32, copy=False)
    target_len = max(1, int(round(values.size * TARGET_SAMPLE_RATE / float(sample_rate))))
    positions = np.arange(target_len, dtype=np.float64) * (sample_rate / float(TARGET_SAMPLE_RATE))
    positions = positions[positions < values.size]
    if positions.size == 0:
        return np.ascontiguousarray(values[-1:], dtype=np.float32)
    idx = np.floor(positions).astype(np.int64)
    frac = (positions - idx).astype(np.float32)
    next_idx = np.minimum(idx + 1, values.size - 1)
    output = values[idx] * (1.0 - frac) + values[next_idx] * frac
    return np.ascontiguousarray(output, dtype=np.float32)


def _decode_wav16_file(path: Path) -> tuple[Any, int] | None:
    """尝试用标准库读取 16-bit PCM WAV，返回 (float32 单声道数组, 采样率)；不适用时返回 None。"""
    np = _import_numpy()
    try:
        with wave.open(str(path), "rb") as reader:
            if reader.getcomptype() != "NONE" or reader.getsampwidth() != 2:
                return None
            channels = reader.getnchannels()
            sample_rate = reader.getframerate()
            frames = reader.readframes(reader.getnframes())
    except (wave.Error, EOFError, OSError):
        return None
    if channels < 1 or sample_rate <= 0:
        return None
    data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        usable = (data.size // channels) * channels
        data = data[:usable].reshape(-1, channels).mean(axis=1, dtype=np.float32)
    return np.ascontiguousarray(data, dtype=np.float32), int(sample_rate)


# ---------------------------------------------------------------------------
# LocalASR
# ---------------------------------------------------------------------------


class LocalASR:
    """faster-whisper 本地离线识别封装（懒加载；CPU int8；不保存录音；不联网）。"""

    def __init__(
        self,
        model_dir: str | os.PathLike[str] | None = None,
        compute_type: str = "int8",
        language: str | None = "auto",
        device: str = "cpu",
        cloud_config: Any = None,
        *,
        beam_size: int = 2,
        cpu_threads: int = 0,
        initial_prompt: str | None = None,
    ) -> None:
        if not isinstance(compute_type, str) or not compute_type.strip():
            raise ValueError(f"compute_type 必须是非空字符串，收到 {compute_type!r}")
        if not isinstance(device, str) or not device.strip():
            raise ValueError(f"device 必须是非空字符串，收到 {device!r}")
        if isinstance(beam_size, bool) or not isinstance(beam_size, int) or beam_size < 1:
            raise ValueError(f"beam_size 必须是 >=1 的整数，收到 {beam_size!r}")
        if isinstance(cpu_threads, bool) or not isinstance(cpu_threads, int) or cpu_threads < 0:
            raise ValueError(f"cpu_threads 必须是 >=0 的整数，收到 {cpu_threads!r}")
        # 校验 language 可规范化（不锁定识别时传入值）
        normalize_language(language)
        self.model_dir: str = (
            os.fspath(model_dir) if model_dir is not None and str(model_dir).strip() else str(DEFAULT_WHISPER_DIR)
        )
        self.compute_type: str = compute_type.strip()
        self.language: str | None = language
        self.device: str = device.strip()
        self.cloud_config: Any = cloud_config  # 仅保存；本模块绝不联网/调用云端
        self.beam_size: int = beam_size
        self.cpu_threads: int = cpu_threads
        self.initial_prompt: str | None = initial_prompt if (isinstance(initial_prompt, str) and initial_prompt.strip()) else None

        self._model: Any = None
        self._model_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._resolved_for_loaded: Path | None = None
        self.last_detected_language: str | None = None
        self.last_language_probability: float | None = None
        self.last_duration: float | None = None
        self.last_load_seconds: float | None = None
        self.last_transcribe_seconds: float | None = None

    # -- 状态 -------------------------------------------------------------
    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def model_path(self) -> Path | None:
        """解析到的本地模型目录；未找到/不完整则为 None。"""
        try:
            return resolve_model_dir(self.model_dir)
        except ASRUnavailableError:
            return None

    def resolve_model_dir(self) -> Path:
        """返回解析到的本地模型目录；找不到/不完整抛 ``ASRUnavailableError``。"""
        return resolve_model_dir(self.model_dir)

    def available(self) -> tuple[bool, str]:
        """报告本地 ASR 是否可用（不加载模型权重、不联网）。"""
        dep_ok, dep_msg = _dependency_status()
        model_dir: Path | None = None
        model_msg: str | None = None
        try:
            model_dir = resolve_model_dir(self.model_dir)
        except ASRUnavailableError as exc:
            model_msg = str(exc)
        if not dep_ok and model_msg is not None:
            return False, f"{dep_msg}；{model_msg}"
        if not dep_ok:
            return False, dep_msg
        if model_msg is not None or model_dir is None:
            return False, model_msg or "本地 faster-whisper 模型不可用"
        return (
            True,
            f"{dep_msg} 就绪（本地模型：{model_dir}；device={self.device}；compute_type={self.compute_type}；"
            f"language={self.language or 'auto'}；beam_size={self.beam_size}）",
        )

    # -- 加载 -------------------------------------------------------------
    def load(self) -> None:
        """显式加载模型（可在后台线程预热）；失败抛 ``ASRUnavailableError``。"""
        self._require_model()

    def _require_model(self) -> Any:
        model = self._model
        if model is not None:
            return model
        with self._model_lock:
            if self._model is not None:
                return self._model
            dep_ok, dep_msg = _dependency_status()
            if not dep_ok:
                raise ASRUnavailableError(dep_msg)
            try:
                model_dir = resolve_model_dir(self.model_dir)
            except ASRUnavailableError:
                raise
            # 双保险：即使某版本不支持 local_files_only，本地绝对目录也绝不会触发联网下载。
            from faster_whisper import WhisperModel
            started = time.perf_counter()
            try:
                try:
                    model = WhisperModel(
                        str(model_dir),
                        device=self.device,
                        compute_type=self.compute_type,
                        cpu_threads=self.cpu_threads,
                        local_files_only=True,
                    )
                except TypeError:
                    # 兼容旧版 faster-whisper 没有 local_files_only 形参
                    model = WhisperModel(
                        str(model_dir),
                        device=self.device,
                        compute_type=self.compute_type,
                        cpu_threads=self.cpu_threads,
                    )
            except Exception as exc:
                raise ASRUnavailableError(
                    f"加载 faster-whisper 模型失败（{model_dir}；device={self.device}；compute_type={self.compute_type}）："
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            self._resolved_for_loaded = model_dir
            self.last_load_seconds = time.perf_counter() - started
            self._model = model
            return model

    # -- 识别核心 ---------------------------------------------------------
    def _transcribe_audio(self, audio: Any, language: str | None, source: str) -> str:
        model = self._require_model()
        lang = normalize_language(self.language if language is None else language)
        kwargs: dict[str, Any] = {
            "language": lang,
            "beam_size": self.beam_size,
            "vad_filter": False,  # 录音端已按下/松开或 VAD 切分，避免二次 VAD 延迟与误切
            "condition_on_previous_text": False,  # 短句独立识别，防止串句/重复
            "without_timestamps": True,
            "temperature": 0.0,
            "task": "transcribe",
        }
        if self.initial_prompt:
            kwargs["initial_prompt"] = self.initial_prompt
        started = time.perf_counter()
        with self._infer_lock:
            try:
                segments, info = model.transcribe(audio, **kwargs)
                parts: list[str] = []
                heard_echo = False
                for segment in segments:
                    text = getattr(segment, "text", "") or ""
                    if text.strip() and _is_prompt_echo(text, self.initial_prompt):
                        heard_echo = True
                        continue
                    parts.append(text)
            except ASRUnavailableError:
                raise
            except Exception as exc:
                raise ASRError(f"faster-whisper 识别失败（{source}）：{type(exc).__name__}: {exc}") from exc
            if info is not None:
                detected = getattr(info, "language", None)
                probability = getattr(info, "language_probability", None)
                duration = getattr(info, "duration", None)
                self.last_detected_language = str(detected) if detected is not None else None
                try:
                    self.last_language_probability = float(probability) if probability is not None else None
                except (TypeError, ValueError):
                    self.last_language_probability = None
                try:
                    self.last_duration = float(duration) if duration is not None else None
                except (TypeError, ValueError):
                    self.last_duration = None
            self.last_transcribe_seconds = time.perf_counter() - started
        result = "".join(parts).strip()
        # 即使只检测到提示词回声也返回空串（上层会提示没听清），绝不把提示词送进对话。
        return "" if heard_echo and not result else result

    def transcribe_samples(self, samples: Any, sample_rate: int = 16000, language: str | None = None) -> str:
        """识别 float32/int16 波形（一维或 ``(frames, channels)``）；非 16 kHz 自动重采样。"""
        np = _import_numpy()
        if isinstance(sample_rate, bool) or not isinstance(sample_rate, int):
            raise ValueError(f"sample_rate 必须是整数，收到 {sample_rate!r}")
        if sample_rate <= 0:
            raise ValueError(f"sample_rate 必须为正整数，收到 {sample_rate!r}")
        array = np.asarray(samples)
        if array.ndim == 2:
            if array.shape[1] < 1 or array.shape[0] < 1:
                return ""
            array = array.astype(np.float32, copy=False).mean(axis=1, dtype=np.float32)
        elif array.ndim != 1:
            raise ValueError(f"samples 必须是一维或二维（帧×通道）数组，收到 shape={array.shape}")
        if array.size == 0:
            return ""
        if array.dtype == np.int16:
            waveform = array.astype(np.float32) / 32768.0
        else:
            waveform = np.ascontiguousarray(array, dtype=np.float32)
            np.nan_to_num(waveform, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
            np.clip(waveform, -1.0, 1.0, out=waveform)
        waveform = _resample_to_16k(waveform, sample_rate)
        if waveform.size == 0:
            return ""
        return self._transcribe_audio(waveform, language, source=f"samples@{sample_rate}Hz")

    def transcribe_pcm16(self, pcm_bytes: bytes | bytearray | memoryview, sample_rate: int = 16000, language: str | None = None) -> str:
        """识别单声道 s16le PCM 字节（如 sounddevice 的 ``int16`` 原始帧）；空输入返回 ``""``。"""
        if not isinstance(pcm_bytes, (bytes, bytearray, memoryview)):
            raise TypeError(f"pcm_bytes 必须是 bytes/bytearray/memoryview，收到 {type(pcm_bytes).__name__}")
        view = memoryview(pcm_bytes)
        if view.nbytes == 0:
            return ""
        if view.nbytes % 2:
            raise ValueError(f"PCM16 字节数必须为偶数（每个样本 2 字节），收到 {view.nbytes}")
        np = _import_numpy()
        data = np.frombuffer(view, dtype="<i2").astype(np.float32) / 32768.0
        return self.transcribe_samples(data, sample_rate=sample_rate, language=language)

    def transcribe_file(self, path: str | os.PathLike[str], language: str | None = None) -> str:
        """识别本地音频文件；不存在抛 ``FileNotFoundError``，空文件返回 ``""``。"""
        p = Path(os.path.expandvars(os.path.expanduser(os.fspath(path))))
        if not p.exists():
            raise FileNotFoundError(f"待识别音频文件不存在：{p}")
        if not p.is_file():
            raise IsADirectoryError(f"待识别音频路径不是文件：{p}")
        try:
            if p.stat().st_size == 0:
                return ""
        except OSError:
            pass
        if p.suffix.lower() == ".wav":
            decoded = _decode_wav16_file(p)
            if decoded is not None:
                samples, sample_rate = decoded
                if samples.size == 0:
                    return ""
                return self.transcribe_samples(samples, sample_rate=sample_rate, language=language)
        # 其它格式或非 16-bit WAV：交给 faster-whisper 自带的解码器（PyAV）；本地路径不会联网。
        return self._transcribe_audio(str(p), language, source=p.name)
