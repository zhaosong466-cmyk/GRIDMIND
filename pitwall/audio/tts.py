"""GRIDMIND 本地语音合成（TTS）：piper-tts 优先，Windows SAPI 仅作回退。

设计要点
--------
* **导入本模块不会加载模型，也不会导入 piper / onnxruntime / numpy**；首次真正合成时才加载。
  piper-tts 1.9.x 的实际模块名是 ``piper_tts``（``piper`` 仅为弃用兼容别名），本模块优先导入
  ``piper_tts`` 并保留对旧版 ``piper`` 包（如 1.3.x）的兼容。
* **不联网、不下载任何内容**。模型缺失或依赖未安装时，``available()`` 返回 ``(False, 原因)``，
  合成时抛出带清晰说明的 ``TTSError``（若启用了回退且 SAPI 可用则走 SAPI）。
* 默认自动发现本工程 ``models/piper/zh_CN-huayan-medium.onnx``（随附 ``.onnx.json``）；
  也可用环境变量 ``GRIDMIND_PIPER_MODEL`` 或构造参数指向其它模型。
* 输出永远是完整的 WAV 字节（RIFF/WAVE，PCM s16le 单声道，采样率随后端：huayan 为 22050 Hz，
  SAPI 通常为 22050 Hz），可直接交 ``wave`` / ``sounddevice`` / ``play_wav`` 播放。

公开接口
--------
``class LocalTTS(config_path=None, rate=1.0, *, model_path=None, use_sapi_fallback=True, timeout=30.0, sapi_voice=None)``
    ``config_path`` 可为以下任意一种（``None`` 表示自动发现默认模型）：

    * ``*.onnx`` 模型文件；
    * ``*.onnx.json`` / ``*.json`` Piper 语音配置（onnx 取同名 ``.onnx``）；
    * 含 ``.onnx`` 的目录；
    * 应用级 JSON 配置（含 ``model_path`` / ``piper_model`` / ``onnx_path`` / ``model`` 字符串字段）。

    ``model_path`` 为显式的模型文件/目录，优先于自动发现。``rate`` ∈ [0.5, 2.0]，1.0 为原速，
    越大越快。``use_sapi_fallback=False`` 时只用 piper，失败直接抛 ``TTSError``。

    ``available() -> tuple[bool, str]``
        不加载模型；报告当前实际可用的后端及原因（piper 就绪 / SAPI 回退可用 / 都不可用）。
    ``synthesize(text, pitch=0.0, rate=None, *, out_wav=None) -> bytes | pathlib.Path``
        清理文本并合成。``out_wav is None`` 返回完整 WAV ``bytes``；指定 ``out_wav`` 时写出
        WAV 并返回 ``Path``。``pitch`` 为半音偏移 [-6.0, +6.0]，0 为原调；``rate`` 缺省用实例语速。
        （兼容旧式 ``synthesize(text, out_wav_path)``：第二位置参数若为路径字符串/PathLike 且
        ``out_wav`` 未给出，则按输出路径处理。）空文本抛 ``ValueError``；后端失败抛 ``TTSError``。
    ``write_wav(text, path, *, pitch=0.0, rate=None) -> pathlib.Path``
        合成并原子写入 ``path``（自动建父目录），返回 ``Path``。
    ``synthesize_pcm16(text, pitch=0.0, rate=None) -> tuple[bytes, int]``
        返回 ``(pcm_s16le_mono_bytes, sample_rate)``，便于直接送 sounddevice。
    ``clean_text(text)``（模块级函数，亦为 ``LocalTTS.clean_text``）
        去掉 Markdown/代码/链接/emoji，把常用符号单位改写成适合普通话朗读的形式。
    ``discover_piper_model(directory=None) -> Path | None``
        在目录中查找 ``.onnx``（不联网）。
    ``refresh() -> None``
        重新探测模型文件（例如模型在实例创建后才下载完成）；下次可用性检查/合成即生效。

实现说明：piper 语速通过 ``length_scale = 1 / rate`` 控制；若指定 ``pitch``，piper 后端在生成后
做线性插值重采样并等量补偿时长（会轻微移动共振峰，并非专业保形变调；默认 0 不启用）。
SAPI 后端使用 SSML ``prosody`` 的 rate/pitch 百分比。全流程线程安全，不调用任何云端/edge-tts。
"""

from __future__ import annotations

import array
import importlib
import io
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Final

__all__ = [
    "DEFAULT_MODEL_STEM",
    "DEFAULT_PIPER_DIR",
    "LocalTTS",
    "PITCH_RANGE",
    "PiperTTS",
    "RATE_RANGE",
    "TTSError",
    "clean_text",
    "discover_piper_model",
]

DEFAULT_MODEL_STEM: Final[str] = "zh_CN-huayan-medium"
DEFAULT_PIPER_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "models" / "piper"
RATE_RANGE: Final[tuple[float, float]] = (0.5, 2.0)
PITCH_RANGE: Final[tuple[float, float]] = (-6.0, 6.0)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class TTSError(RuntimeError):
    """本地 TTS 后端不可用或合成失败。消息中保留后端原始原因。"""


# ---------------------------------------------------------------------------
# 纯函数：数值校验、WAV 处理
# ---------------------------------------------------------------------------


def _validate_rate(rate: Any) -> float:
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise ValueError(f"rate 必须是数值，收到 {rate!r}")
    value = float(rate)
    if not math.isfinite(value) or not (RATE_RANGE[0] <= value <= RATE_RANGE[1]):
        raise ValueError(f"rate 必须在 [{RATE_RANGE[0]}, {RATE_RANGE[1]}] 内，收到 {rate!r}")
    return value


def _validate_pitch(pitch: Any) -> float:
    if isinstance(pitch, bool) or not isinstance(pitch, (int, float)):
        raise ValueError(f"pitch 必须是数值（半音），收到 {pitch!r}")
    value = float(pitch)
    if not math.isfinite(value) or not (PITCH_RANGE[0] <= value <= PITCH_RANGE[1]):
        raise ValueError(f"pitch 必须在 [{PITCH_RANGE[0]}, {PITCH_RANGE[1]}] 半音内，收到 {pitch!r}")
    return value


def _pcm16_to_wav(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """把 s16le PCM 字节封装为规范 WAV 字节。"""
    if channels != 1:
        raise ValueError("仅支持单声道 PCM")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(int(sample_rate))
        writer.writeframes(pcm)
    return buffer.getvalue()


def _decode_wav16_mono(data: bytes, source: str = "TTS") -> tuple[bytes, int]:
    """解析 WAV -> (单声道 s16le PCM, 采样率)；非 16-bit PCM 或损坏时抛 TTSError。"""
    try:
        with wave.open(io.BytesIO(data), "rb") as reader:
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            sample_rate = reader.getframerate()
            frames = reader.getnframes()
            compression = reader.getcomptype()
            pcm = reader.readframes(frames)
    except Exception as exc:
        raise TTSError(f"{source} 输出不是有效的 WAV：{type(exc).__name__}: {exc}") from exc
    if compression != "NONE" or width != 2:
        raise TTSError(f"{source} 输出必须是 16-bit PCM，实际 comptype={compression!r}, sampwidth={width}")
    if sample_rate <= 0 or channels < 1:
        raise TTSError(f"{source} 输出 WAV 头非法：sample_rate={sample_rate}, channels={channels}")
    if channels > 1:
        samples = array.array("h")
        samples.frombytes(pcm)
        if sys.byteorder != "little":
            samples.byteswap()
        if len(samples) % channels:
            del samples[len(samples) - (len(samples) % channels):]
        mono = array.array("h", (int(round(sum(samples[i : i + channels]) / channels)) for i in range(0, len(samples), channels)))
        if sys.byteorder != "little":
            mono.byteswap()
        pcm = mono.tobytes()
    return pcm, sample_rate


def _resample_pcm16(pcm: bytes, factor: float) -> bytes:
    """按因子 ``factor`` 重采样（输出第 n 点取输入 n*factor 处，线性插值）。

    factor > 1 音高升高、时长变短；factor < 1 音高降低、时长变长。仅用于可选的轻微音高偏移。
    """
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    n_in = len(samples)
    if n_in == 0 or abs(factor - 1.0) < 1e-9:
        return pcm
    n_out = max(1, int(round(n_in / factor)))
    out = array.array("h", [0]) * n_out
    last = n_in - 1
    for i in range(n_out):
        pos = i * factor
        j = int(pos)
        if j >= last:
            out[i] = samples[last]
            continue
        frac = pos - j
        s0 = samples[j]
        out[i] = int(round(s0 + (samples[j + 1] - s0) * frac))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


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


# ---------------------------------------------------------------------------
# 文本清理（适合普通话语音朗读）
# ---------------------------------------------------------------------------

_RE_FENCED_CODE = re.compile(r"```[^\n`]*\n?.*?```", re.S)
_RE_MD_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RE_URL = re.compile(r"(?:https?://|ftp://|www\.)[^\s<>\"'）】]+", re.I)
_RE_HTML_TAG = re.compile(r"</?[A-Za-z][^>\n]{0,120}>")
_RE_INLINE_CODE = re.compile(r"`([^`\n]*)`")
_RE_HEADING = re.compile(r"(?m)^\s{0,3}#{1,6}\s*")
_RE_BLOCKQUOTE = re.compile(r"(?m)^\s{0,3}(?:>\s?)+")
_RE_LIST_MARK = re.compile(r"(?m)^\s{0,3}(?:[-+*•●▪◦]|\d{1,2}[.)、])\s+")
_RE_TABLE_RULE = re.compile(r"(?m)^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{0,}:?\s*\|?\s*$")
_RE_EMPHASIS = re.compile(r"\*\*|__|~~|(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)")
_RE_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\u2600-\u27bf\ufe0e\ufe0f\u200d\u20e3\u2b00-\u2bff\u2190-\u21ff\u2300-\u23ff]"
)
_RE_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_RE_MULTI_SPACE = re.compile(r"[ \t\u3000\u00a0]+")
_RE_MULTI_COMMA = re.compile(r"[，,]{2,}")
_RE_COMMA_BEFORE_STOP = re.compile(r"[，,、]\s*([。！？!?；;])")
_RE_SPACE_BEFORE_PUNCT = re.compile(r"\s+([，。！？；：、,.!?;:])")
_RE_DIGIT_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*[%％]")
_RE_DIGIT_SECONDS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:s|sec)\b", re.I)
_RE_DIGIT_DASH = re.compile(r"(?<=\d)\s*[–—]\s*(?=\d)")

_STOP_PUNCT = "。！？!?；;：:，,、…—"
_TRAILING_TRIM = " \t\r\n，,、；;：:"


def clean_text(text: str) -> str:
    """把任意 Markdown/富文本回答清理成适合语音朗读的普通话纯文本。

    * 删除围栏代码块、图片、URL、HTML 标签、emoji、加粗/斜体/标题/列表/表格装饰符；
    * 保留链接与行内代码的可读文字；
    * ``78%`` -> ``百分之78``、``℃`` -> ``摄氏度``、``km/h`` -> ``公里每小时`` 等；
    * 换行/列表项在缺标点的行尾补中文逗号形成自然停顿；
    * 清理后为空则返回 ``""``（由 ``synthesize`` 抛 ``ValueError``）。
    """
    if not isinstance(text, str):
        raise TypeError(f"text 必须是 str，收到 {type(text).__name__}")
    value = text.replace("\r\n", "\n").replace("\r", "\n").replace("\ufeff", "")
    value = _RE_FENCED_CODE.sub("\n", value)
    value = _RE_MD_IMAGE.sub("", value)
    value = _RE_MD_LINK.sub(r"\1", value)
    value = _RE_URL.sub("", value)
    value = _RE_HTML_TAG.sub("", value)
    value = _RE_INLINE_CODE.sub(r"\1", value)

    # 逐行清理 Markdown 结构
    cleaned_lines: list[str] = []
    for raw_line in value.split("\n"):
        line = raw_line
        if not line.strip():
            cleaned_lines.append("")
            continue
        if _RE_TABLE_RULE.match(line):
            continue
        line = _RE_HEADING.sub("", line)
        line = _RE_BLOCKQUOTE.sub("", line)
        line = _RE_LIST_MARK.sub("", line)
        line = line.replace("|", "，").replace("｜", "，")
        line = _RE_EMPHASIS.sub("", line)
        line = line.strip()
        if line:
            cleaned_lines.append(line)

    joined = "\n".join(cleaned_lines)
    # 语义改写：先处理箭头/对比符，再处理数字单位（避免被后面的符号替换拆开）。
    joined = joined.replace("→", "到").replace("=>", "到").replace("⇒", "到")
    joined = joined.replace("↑", "上升").replace("↓", "下降").replace("±", "正负").replace("≈", "约")
    joined = joined.replace("&", "和").replace("×", "乘").replace("÷", "除以")
    joined = joined.replace("~", "约") if re.search(r"~\s*\d", joined) else joined
    joined = _RE_DIGIT_DASH.sub(" 到 ", joined)
    joined = joined.replace("—", "，").replace("–", "，").replace("…", "，").replace("⋯", "，")
    joined = joined.replace("℃", "摄氏度").replace("°C", "摄氏度").replace("°c", "摄氏度").replace("°", "度")
    joined = _RE_DIGIT_PERCENT.sub(r"百分之\1", joined).replace("％", "百分之").replace("%", "百分之")
    joined = _RE_DIGIT_SECONDS.sub(r"\1秒", joined)
    for unit, spoken in (
        ("km/h", "公里每小时"),
        ("km/hr", "公里每小时"),
        ("kmh", "公里每小时"),
        ("KM/H", "公里每小时"),
        ("m/s", "米每秒"),
        ("rpm", "转每分"),
        ("kg", "公斤"),
        ("mm", "毫米"),
        ("cm", "厘米"),
        ("mL", "毫升"),
        ("kW", "千瓦"),
    ):
        joined = joined.replace(unit, spoken)
    joined = joined.replace("km", "公里")
    joined = _RE_EMOJI.sub("", joined)
    # 剩余的 Markdown 标点 / 普通下划线强调
    joined = joined.replace("**", "").replace("__", "").replace("~~", "").replace("`", "")
    joined = joined.replace("“", "“").replace("”", "”")  # 保留中文引号
    joined = _RE_MULTI_SPACE.sub(" ", joined)

    # 行合并：行尾没有停顿标点时补中文逗号
    pieces: list[str] = []
    for line in joined.split("\n"):
        line = line.strip(" \t，,、；;")
        line = _RE_MULTI_COMMA.sub("，", line).strip()
        if not line:
            continue
        pieces.append(line)
    merged = ""
    for piece in pieces:
        if not merged:
            merged = piece
        elif merged[-1] in _STOP_PUNCT:
            merged += piece
        else:
            merged += "，" + piece
    merged = _RE_MULTI_COMMA.sub("，", merged)
    merged = _RE_COMMA_BEFORE_STOP.sub(r"\1", merged)
    merged = _RE_SPACE_BEFORE_PUNCT.sub(r"\1", merged)
    merged = re.sub(r"([，。！？；：、])\s+", r"\1", merged)
    merged = re.sub(r"[，,]\s*[，,]+", "，", merged)
    merged = _RE_MULTI_SPACE.sub(" ", merged)
    merged = merged.strip(_TRAILING_TRIM)
    return merged


# ---------------------------------------------------------------------------
# Piper 模型发现
# ---------------------------------------------------------------------------


def _resolve_local_path(value: str | os.PathLike[str], base: Path | None = None) -> Path:
    raw = os.path.expandvars(os.path.expanduser(str(value).strip()))
    p = Path(raw)
    if not p.is_absolute() and base is not None:
        p = base / p
    return p


def discover_piper_model(directory: str | os.PathLike[str] | None = None) -> Path | None:
    """在 ``directory``（默认 ``models/piper``）中查找可用的 ``.onnx`` 模型；找不到返回 None。

    优先 ``zh_CN-huayan-medium.onnx``，其次任意 zh_CN *huayan* 模型，再次字典序第一个 .onnx。
    只检查给定目录及其直接子目录，不联网、不扫描磁盘其它位置。
    """
    base = Path(directory) if directory is not None else DEFAULT_PIPER_DIR
    if base.is_file():
        return base if base.suffix.lower() == ".onnx" else None
    if not base.is_dir():
        return None
    candidates: list[Path] = list(base.glob("*.onnx"))
    if not candidates:
        for sub in sorted(base.iterdir()):
            if sub.is_dir() and not sub.name.startswith("."):
                candidates.extend(sub.glob("*.onnx"))
    if not candidates:
        return None
    preferred = base / f"{DEFAULT_MODEL_STEM}.onnx"
    for candidate in candidates:
        if candidate.name == preferred.name and candidate.parent == base:
            return candidate
    for candidate in sorted(candidates):
        lower = candidate.name.lower()
        if "huayan" in lower and "zh_cn" in lower:
            return candidate
    return sorted(candidates)[0]


def _find_voice_config(model_path: Path) -> Path | None:
    candidates = [Path(str(model_path) + ".json")]
    alt = model_path.with_suffix(".json")
    if alt != candidates[0]:
        candidates.append(alt)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _looks_like_piper_voice_config(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if "audio" in data and isinstance(data.get("audio"), dict) and (
        "inference" in data or "espeak" in data or "phoneme_type" in data or "phoneme_id_map" in data
    ):
        return True
    return False


def _extract_model_from_app_config(data: dict[str, Any], base_dir: Path) -> Path | None:
    containers: list[dict[str, Any]] = [data]
    for key in ("piper", "tts", "local_tts", "audio"):
        nested = data.get(key)
        if isinstance(nested, dict):
            containers.append(nested)
    for container in containers:
        for key in ("model_path", "piper_model", "model_file", "onnx_path", "onnx", "model"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                candidate = _resolve_local_path(value, base_dir)
                if candidate.suffix.lower() in {".onnx", ".json"} or candidate.is_dir():
                    return candidate
    return None


# ---------------------------------------------------------------------------
# piper 依赖导入状态 / SAPI 探测（进程级缓存）
# ---------------------------------------------------------------------------

_PIPER_IMPORT_LOCK = threading.Lock()
_PIPER_IMPORT_STATUS: tuple[bool, str] | None = None
_PIPER_MODULE: Any = None


def _piper_import_status() -> tuple[bool, str]:
    """尝试导入 piper 库（不加载模型），结果进程级缓存。

    piper-tts >= 1.9 的真实包名是 ``piper_tts``（``piper`` 只是会发弃用警告的兼容别名）；
    旧版 1.2/1.3 等只有 ``piper``。因此先尝试 ``piper_tts``，ModuleNotFoundError 再回退旧名。
    """
    global _PIPER_IMPORT_STATUS, _PIPER_MODULE
    if _PIPER_IMPORT_STATUS is not None:
        return _PIPER_IMPORT_STATUS
    with _PIPER_IMPORT_LOCK:
        if _PIPER_IMPORT_STATUS is None:
            errors: list[str] = []
            imported = None
            for name in ("piper_tts", "piper"):
                try:
                    imported = importlib.import_module(name)
                except ModuleNotFoundError as exc:
                    errors.append(f"{name}: {exc}")
                    # 若 piper_tts 存在但缺少其内部依赖（onnxruntime 等），换旧别名也无济于事。
                    if name == "piper_tts" and getattr(exc, "name", None) != "piper_tts":
                        break
                    continue
                except Exception as exc:  # onnxruntime DLL 缺失等
                    errors.append(f"{name}: {type(exc).__name__}: {exc}")
                    break
                else:
                    _PIPER_MODULE = imported
                    version = getattr(imported, "__version__", None) or "已安装"
                    _PIPER_IMPORT_STATUS = (True, f"{name} {version}")
                    break
            if imported is None:
                _PIPER_IMPORT_STATUS = (False, "无法导入 piper-tts：" + "；".join(errors))
    return _PIPER_IMPORT_STATUS


def _get_piper_module() -> Any:
    """返回已导入的 piper/piper_tts 模块；不可用时抛 TTSError。"""
    ok, msg = _piper_import_status()
    if not ok or _PIPER_MODULE is None:
        raise TTSError(msg)
    return _PIPER_MODULE


def _powershell_exe() -> str | None:
    if platform.system() == "Windows":
        windows_dir = os.environ.get("SystemRoot", r"C:\Windows")
        classic = Path(windows_dir) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if classic.is_file():
            return str(classic)
    for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
        located = shutil.which(name)
        if located:
            return located
    return None


_SAPI_LOCK = threading.Lock()
_SAPI_STATUS: tuple[bool, str] | None = None

_SAPI_PROBE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $count = 0
    foreach ($v in $synth.GetInstalledVoices()) {
        if ($v.Enabled) { $count += 1 }
    }
    Write-Output $count
} finally {
    $synth.Dispose()
}
"""


def _sapi_status(force: bool = False) -> tuple[bool, str]:
    """探测 Windows SAPI（System.Speech）是否有可用语音；结果进程级缓存。"""
    global _SAPI_STATUS
    if _SAPI_STATUS is not None and not force:
        return _SAPI_STATUS
    with _SAPI_LOCK:
        if _SAPI_STATUS is not None and not force:
            return _SAPI_STATUS
        if platform.system() != "Windows":
            _SAPI_STATUS = (False, "SAPI 回退仅支持 Windows")
            return _SAPI_STATUS
        exe = _powershell_exe()
        if not exe:
            _SAPI_STATUS = (False, "未找到 Windows PowerShell，SAPI 回退不可用")
            return _SAPI_STATUS
        try:
            completed = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _SAPI_PROBE_SCRIPT],
                capture_output=True,
                timeout=12.0,
                creationflags=_CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            _SAPI_STATUS = (False, "探测 Windows SAPI 超时")
            return _SAPI_STATUS
        except OSError as exc:
            _SAPI_STATUS = (False, f"无法启动 Windows PowerShell：{exc}")
            return _SAPI_STATUS
        stdout = completed.stdout.decode("utf-8", errors="replace").strip()
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        last_line = stdout.splitlines()[-1].strip() if stdout else ""
        if completed.returncode == 0 and last_line.isdigit() and int(last_line) > 0:
            _SAPI_STATUS = (True, f"Windows SAPI 回退可用（{int(last_line)} 个语音）")
        else:
            detail = (stderr or stdout or f"exit {completed.returncode}").splitlines()[-1][:300]
            _SAPI_STATUS = (False, f"Windows SAPI 回退不可用：{detail}")
        return _SAPI_STATUS


# SAPI 子进程脚本（纯 ASCII；文本/路径经环境变量以 Unicode 传递，避免注入与编码问题）。
_SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $out = $env:GRIDMIND_TTS_OUT
    $text = $env:GRIDMIND_TTS_TEXT
    $lang = $env:GRIDMIND_TTS_LANG
    $preferred = $env:GRIDMIND_TTS_VOICE
    $selected = $false
    if ($preferred) {
        foreach ($v in $synth.GetInstalledVoices()) {
            if ($v.Enabled -and $v.VoiceInfo.Name -eq $preferred) {
                $synth.SelectVoice($v.VoiceInfo.Name)
                $selected = $true
                break
            }
        }
        if (-not $selected) { throw "Requested SAPI voice not installed: $preferred" }
    } elseif ($lang -eq 'zh') {
        foreach ($v in $synth.GetInstalledVoices()) {
            if ($v.Enabled -and $v.VoiceInfo.Culture.Name -like 'zh*') {
                $synth.SelectVoice($v.VoiceInfo.Name)
                break
            }
        }
    }
    $synth.SetOutputToWaveFile($out)
    $xml = [System.Security.SecurityElement]::Escape($text)
    $markup = '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="' + $env:GRIDMIND_TTS_LANGATTR + '"><prosody rate="' + $env:GRIDMIND_TTS_RATEPCT + '" pitch="' + $env:GRIDMIND_TTS_PITCHPCT + '">' + $xml + '</prosody></speak>'
    $synth.SpeakSsml($markup)
} finally {
    $synth.Dispose()
}
"""


# ---------------------------------------------------------------------------
# LocalTTS
# ---------------------------------------------------------------------------


class LocalTTS:
    """本地离线语音合成：piper-tts 优先，Windows SAPI 仅当 piper 不可用时回退。"""

    def __init__(
        self,
        config_path: str | os.PathLike[str] | None = None,
        rate: float = 1.0,
        *,
        model_path: str | os.PathLike[str] | None = None,
        use_sapi_fallback: bool = True,
        timeout: float = 30.0,
        sapi_voice: str | None = None,
    ) -> None:
        self.rate = rate  # 经 property 校验
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(float(timeout)) or float(timeout) <= 0:
            raise ValueError(f"timeout 必须是正数（秒），收到 {timeout!r}")
        self.timeout: float = float(timeout)
        self.config_path: Path | None = Path(config_path) if config_path is not None else None
        self._requested_model_path: Path | None = Path(model_path) if model_path is not None else None
        self.use_sapi_fallback: bool = bool(use_sapi_fallback)
        self.sapi_voice: str | None = str(sapi_voice) if sapi_voice else None

        # 运行期状态（供 UI/日志观察）
        self.last_backend: str | None = None
        self.last_error: str | None = None

        self._lock = threading.RLock()
        self._piper_voice: Any = None
        self._loaded_model_key: tuple[str, str] | None = None
        self.model_path: Path | None = None
        self.voice_config_path: Path | None = None
        self._discovery_error: str | None = None
        with self._lock:
            self._resolve_paths()

    # -- 语速 -------------------------------------------------------------
    @property
    def rate(self) -> float:
        return self._rate

    @rate.setter
    def rate(self, value: float) -> None:
        self._rate = _validate_rate(value)

    @staticmethod
    def clean_text(text: str) -> str:
        """模块级 ``clean_text`` 的静态方法形式。"""
        return clean_text(text)

    # -- 模型发现 ---------------------------------------------------------
    def _resolve_paths(self) -> None:
        """解析 config_path/model_path 得到 self.model_path 与 self.voice_config_path。"""
        self.model_path = None
        self.voice_config_path = None
        self._discovery_error = None

        cfg: Path | None = self.config_path
        requested_model: Path | None = self._requested_model_path
        # model_path 若给的是 json，则当作配置处理
        if requested_model is not None and requested_model.suffix.lower() == ".json":
            if cfg is None:
                cfg = requested_model
            requested_model = None

        candidate: Path | None = None
        explicit_voice_cfg: Path | None = None
        problems: list[str] = []

        if requested_model is not None:
            if requested_model.is_dir():
                candidate = discover_piper_model(requested_model)
                if candidate is None:
                    problems.append(f"模型目录中未找到 .onnx 文件：{requested_model}")
            else:
                candidate = requested_model
        elif cfg is None:
            env_override = os.environ.get("GRIDMIND_PIPER_MODEL", "").strip()
            if env_override:
                env_model = _resolve_local_path(env_override)
                if env_model.is_dir():
                    candidate = discover_piper_model(env_model)
                    if candidate is None:
                        problems.append(f"GRIDMIND_PIPER_MODEL 指向的目录中没有 .onnx 文件：{env_model}")
                else:
                    candidate = env_model
            else:
                candidate = discover_piper_model()
                if candidate is None:
                    problems.append(
                        f"未找到 Piper 模型：{DEFAULT_PIPER_DIR / (DEFAULT_MODEL_STEM + '.onnx')}（可放置模型或设置 model_path / GRIDMIND_PIPER_MODEL）"
                    )
        if cfg is not None and requested_model is None:
            if cfg.is_dir():
                if candidate is None:
                    candidate = discover_piper_model(cfg)
                    if candidate is None:
                        problems.append(f"模型目录中未找到 .onnx 文件：{cfg}")
            elif not cfg.exists():
                if candidate is None:
                    problems.append(f"Piper 模型/配置文件不存在：{cfg}")
            elif cfg.suffix.lower() == ".json":
                try:
                    data = json.loads(cfg.read_text(encoding="utf-8-sig"))
                except Exception as exc:
                    if candidate is None:
                        problems.append(f"无法解析 TTS 配置 {cfg}：{type(exc).__name__}: {exc}")
                    data = None
                if data is not None:
                    if _looks_like_piper_voice_config(data):
                        explicit_voice_cfg = cfg
                        if candidate is None:
                            name = cfg.name
                            if name.lower().endswith(".onnx.json"):
                                candidate = cfg.with_name(name[: -len(".onnx.json")] + ".onnx")
                            else:
                                candidate = cfg.with_suffix(".onnx")
                            if not candidate.is_file():
                                problems.append(f"由配置推导的 Piper 模型文件不存在：{candidate}")
                    elif isinstance(data, dict):
                        if candidate is None:
                            found = _extract_model_from_app_config(data, cfg.parent)
                            if found is not None:
                                candidate = found
                            else:
                                problems.append(f"配置文件不是 Piper 语音配置，也未包含可用的模型路径字段：{cfg}")
                elif candidate is None and not problems:
                    problems.append(f"无法读取 Piper 配置：{cfg}")
            elif cfg.suffix.lower() == ".onnx":
                if candidate is None:
                    candidate = cfg
            else:
                if candidate is None:
                    problems.append(f"无法识别的 Piper 模型/配置路径：{cfg}")

        if candidate is not None:
            candidate = Path(candidate)
            if not candidate.is_file():
                problems.append(f"Piper 模型文件不存在：{candidate}")
                self._discovery_error = "；".join(dict.fromkeys(problems))
                return
            if candidate.suffix.lower() != ".onnx":
                problems.append(f"Piper 模型应为 .onnx 文件，实际为：{candidate}")
                self._discovery_error = "；".join(dict.fromkeys(problems))
                return
            voice_cfg = explicit_voice_cfg if explicit_voice_cfg is not None else _find_voice_config(candidate)
            if explicit_voice_cfg is not None and not explicit_voice_cfg.is_file():
                problems.append(f"Piper 语音配置文件不存在：{explicit_voice_cfg}")
            elif voice_cfg is None or not voice_cfg.is_file():
                problems.append(f"找不到 Piper 语音配置 JSON（需 {candidate.name}.json）：{candidate}")
            else:
                self.voice_config_path = voice_cfg
            self.model_path = candidate

        if problems or self.model_path is None or self.voice_config_path is None:
            if not problems:
                problems.append("未找到可用的 Piper 模型与语音配置")
            self._discovery_error = "；".join(dict.fromkeys(problems))
            self.model_path = None if self._discovery_error and (self.model_path is None or not self.model_path.is_file()) else self.model_path
            if self.voice_config_path is None:
                # 模型文件存在但配置缺失时仍保留 model_path 供诊断
                pass

    def refresh(self) -> None:
        """重新探测模型/配置（模型在实例创建后才落盘时调用）；已加载语音会一并失效。"""
        with self._lock:
            self._piper_voice = None
            self._loaded_model_key = None
            self._resolve_paths()

    # -- 可用性 -----------------------------------------------------------
    def _piper_status(self) -> tuple[bool, str]:
        """返回 (piper 是否就绪, 说明)，不加载模型。"""
        with self._lock:
            # 模型可能在实例创建后才下载完成：尚未就绪时每次重新探测一遍。
            if self._discovery_error is not None:
                self._resolve_paths()
            if self._discovery_error is not None:
                return False, self._discovery_error
            if self.model_path is None or self.voice_config_path is None:
                return False, "未找到可用的 Piper 模型与语音配置"
            if not self.model_path.is_file():
                return False, f"Piper 模型文件不存在：{self.model_path}"
            if not self.voice_config_path.is_file():
                return False, f"Piper 语音配置文件不存在：{self.voice_config_path}"
        ok, msg = _piper_import_status()
        if not ok:
            return False, msg
        return True, f"piper-tts 就绪（模型：{self.model_path.name}，配置：{self.voice_config_path.name}）"

    def available(self) -> tuple[bool, str]:
        """(是否可合成, 说明)。不联网、不加载模型；仅当 piper 不可用且启用回退时才探测 SAPI。"""
        piper_ok, piper_msg = self._piper_status()
        if piper_ok:
            return True, piper_msg
        if not self.use_sapi_fallback:
            return False, piper_msg
        sapi_ok, sapi_msg = _sapi_status()
        if sapi_ok:
            return True, f"{sapi_msg}；Piper 不可用：{piper_msg}"
        return False, f"Piper 不可用：{piper_msg}；{sapi_msg}"

    # -- piper 后端 -------------------------------------------------------
    def _load_piper_voice(self) -> Any:
        """加载 PiperVoice（调用方需已持有 self._lock）。"""
        if self._piper_voice is not None:
            return self._piper_voice
        assert self.model_path is not None and self.voice_config_path is not None
        piper = _get_piper_module()
        voice_cls = getattr(piper, "PiperVoice", None)
        if voice_cls is None or not hasattr(voice_cls, "load"):
            raise TTSError("当前安装的 piper-tts 缺少 PiperVoice.load API，请安装 piper-tts>=1.9（piper_tts）或兼容的旧版")
        try:
            # Keep downloaded phonemizer resources (e.g. Chinese g2pW) inside workspace model dir.
            voice = voice_cls.load(
                str(self.model_path), config_path=str(self.voice_config_path),
                download_dir=str((self.model_path.parent / "_resources").resolve()),
            )
        except TypeError:
            # Compatibility with older piper-tts versions without download_dir kwarg.
            voice = voice_cls.load(str(self.model_path), config_path=str(self.voice_config_path))
        except Exception as exc:
            raise TTSError(f"加载 Piper 模型失败（{self.model_path}）：{type(exc).__name__}: {exc}") from exc
        self._piper_voice = voice
        self._loaded_model_key = (str(self.model_path), str(self.voice_config_path))
        return voice

    def _piper_raw_wav(self, voice: Any, text: str, length_scale: float) -> bytes:
        """调用 piper 语音合成，返回完整 WAV 字节；兼容 piper 1.3+（AudioChunk 流）与旧式 wav_file API。"""
        piper = _get_piper_module()
        synthesis_config_cls = getattr(piper, "SynthesisConfig", None)
        if synthesis_config_cls is not None:
            try:
                syn_config = synthesis_config_cls(length_scale=float(length_scale))
            except TypeError:
                syn_config = synthesis_config_cls()
                try:
                    syn_config.length_scale = float(length_scale)
                except Exception:
                    pass
            result = voice.synthesize(text, syn_config=syn_config)
            # 1.3+ 返回可迭代的 AudioChunk；个别版本可能直接返回 bytes/WAV
            if isinstance(result, (bytes, bytearray)):
                raw = bytes(result)
                if raw[:4] == b"RIFF":
                    wav_bytes = raw
                    pcm, sr = _decode_wav16_mono(wav_bytes, "Piper")
                    return _pcm16_to_wav(pcm, sr)
                raise TTSError("Piper 返回了无法识别的裸字节流（既不是 WAV 也不是 AudioChunk）")
            pcm_parts: list[bytes] = []
            sample_rate: int | None = None
            first_chunk: Any = None
            for chunk in result:
                if first_chunk is None:
                    first_chunk = chunk
                if isinstance(chunk, (bytes, bytearray)):
                    raw = bytes(chunk)
                    if raw[:4] == b"RIFF":
                        pcm, sr = _decode_wav16_mono(raw, "Piper")
                        return _pcm16_to_wav(pcm, sr)
                    pcm_parts.append(raw)
                    continue
                chunk_sr = getattr(chunk, "sample_rate", None)
                if chunk_sr is not None:
                    sample_rate = int(chunk_sr)
                part = getattr(chunk, "audio_int16_bytes", None)
                if part is None:
                    array_getter = getattr(chunk, "audio_int16_array", None)
                    if array_getter is not None:
                        arr = array_getter() if callable(array_getter) else array_getter
                        part = array.array("h", [int(v) for v in arr]).tobytes()
                if part is None:
                    raise TTSError(f"Piper AudioChunk 缺少音频数据（属性：{sorted(dir(chunk))[:12]}...）")
                # piper 每个句子产出一个 chunk 且不插句间静音；这里补 60 ms 让多句更自然。
                if pcm_parts and sample_rate:
                    pcm_parts.append(b"\x00\x00" * int(round(0.060 * sample_rate)))
                pcm_parts.append(bytes(part))
            if sample_rate is None:
                cfg = getattr(voice, "config", None)
                sample_rate = int(getattr(cfg, "sample_rate", 0)) if cfg is not None else 0
                if not sample_rate and first_chunk is not None:
                    sample_rate = int(getattr(first_chunk, "sample_rate", 0) or 0)
            if sample_rate <= 0:
                raise TTSError("无法确定 Piper 输出的采样率")
            if not pcm_parts:
                raise TTSError("Piper 未返回任何音频数据（模型生成了空结果）")
            return _pcm16_to_wav(b"".join(pcm_parts), sample_rate)
        # 旧版 piper（<=1.2）：voice.synthesize(text, wav_file)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav_writer:
            voice.synthesize(text, wav_writer)
        raw_bytes = buffer.getvalue()
        pcm, sr = _decode_wav16_mono(raw_bytes, "Piper")
        return _pcm16_to_wav(pcm, sr)

    def _piper_synthesize(self, text: str, pitch: float, rate: float) -> bytes:
        pitch_factor = 2.0 ** (pitch / 12.0) if pitch != 0.0 else 1.0
        length_scale = (1.0 / rate) * pitch_factor
        with self._lock:
            ok, msg = self._piper_status()
            if not ok:
                raise TTSError(f"Piper 不可用：{msg}")
            voice = self._load_piper_voice()
            key = (str(self.model_path), str(self.voice_config_path))
            if self._loaded_model_key is not None and self._loaded_model_key != key:
                self._piper_voice = None
                voice = self._load_piper_voice()
            try:
                wav_bytes = self._piper_raw_wav(voice, text, length_scale)
            except TTSError:
                raise
            except Exception as exc:
                raise TTSError(f"Piper 合成失败：{type(exc).__name__}: {exc}") from exc
        if pitch != 0.0:
            pcm, sr = _decode_wav16_mono(wav_bytes, "Piper")
            shifted = _resample_pcm16(pcm, pitch_factor)
            wav_bytes = _pcm16_to_wav(shifted, sr)
        return wav_bytes

    # -- SAPI 回退 --------------------------------------------------------
    @staticmethod
    def _signed_percent(fraction: float) -> str:
        return f"{int(round(fraction * 100.0)):+d}%"

    def _sapi_synthesize(self, text: str, pitch: float, rate: float) -> bytes:
        status_ok, status_msg = _sapi_status()
        if not status_ok:
            raise TTSError(status_msg)
        exe = _powershell_exe()
        if not exe:
            raise TTSError("未找到 Windows PowerShell，SAPI 回退不可用")
        lang = "zh" if _RE_CJK.search(text) else "en"
        rate_pct = self._signed_percent(rate - 1.0)
        pitch_pct = self._signed_percent(2.0 ** (pitch / 12.0) - 1.0)
        with tempfile.TemporaryDirectory(prefix="gridmind_tts_") as temp_dir:
            out_path = Path(temp_dir) / "sapi.wav"
            env = os.environ.copy()
            env.update(
                {
                    "GRIDMIND_TTS_OUT": str(out_path),
                    "GRIDMIND_TTS_TEXT": text,
                    "GRIDMIND_TTS_LANG": lang,
                    "GRIDMIND_TTS_LANGATTR": "zh-CN" if lang == "zh" else "en-US",
                    "GRIDMIND_TTS_VOICE": self.sapi_voice or "",
                    "GRIDMIND_TTS_RATEPCT": rate_pct,
                    "GRIDMIND_TTS_PITCHPCT": pitch_pct,
                }
            )
            try:
                completed = subprocess.run(
                    [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _SAPI_SCRIPT],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=self.timeout,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except subprocess.TimeoutExpired as exc:
                raise TTSError(f"SAPI 回退超时（>{self.timeout:g}s）") from exc
            except OSError as exc:
                raise TTSError(f"无法启动 Windows PowerShell 执行 SAPI：{exc}") from exc
            if completed.returncode != 0:
                stderr = completed.stderr.decode("utf-8", errors="replace").strip()
                stdout = completed.stdout.decode("utf-8", errors="replace").strip()
                detail = (stderr or stdout or f"exit {completed.returncode}")[-500:]
                raise TTSError(f"SAPI 返回错误（exit {completed.returncode}）：{detail}")
            if not out_path.is_file() or out_path.stat().st_size <= 43:
                raise TTSError("SAPI 未生成有效音频（可能缺少对应语言的语音包）")
            raw = out_path.read_bytes()
        pcm, sr = _decode_wav16_mono(raw, "SAPI")
        if not pcm:
            raise TTSError("SAPI 生成的是空音频")
        return _pcm16_to_wav(pcm, sr)

    # -- 统一合成入口 -----------------------------------------------------
    def _synthesize_wav_bytes(self, text: str, pitch: float, rate: float) -> bytes:
        piper_ok, piper_msg = self._piper_status()
        piper_error: TTSError | None = None
        if piper_ok:
            try:
                wav_bytes = self._piper_synthesize(text, pitch, rate)
            except TTSError as exc:
                piper_error = exc
            else:
                self.last_backend = "piper"
                self.last_error = None
                return wav_bytes
        else:
            piper_error = TTSError(f"Piper 不可用：{piper_msg}")

        if not self.use_sapi_fallback:
            self.last_backend = None
            self.last_error = str(piper_error)
            raise piper_error

        sapi_ok, sapi_msg = _sapi_status()
        if not sapi_ok:
            self.last_backend = None
            self.last_error = f"{piper_error}；{sapi_msg}"
            raise TTSError(self.last_error)
        try:
            wav_bytes = self._sapi_synthesize(text, pitch, rate)
        except TTSError as exc:
            self.last_backend = None
            self.last_error = f"{piper_error}；SAPI 回退失败：{exc}"
            raise TTSError(self.last_error) from exc
        self.last_backend = "sapi"
        self.last_error = str(piper_error)
        return wav_bytes

    def synthesize(
        self,
        text: str,
        pitch: float = 0.0,
        rate: float | None = None,
        *,
        out_wav: str | os.PathLike[str] | None = None,
        clean: bool = True,
    ) -> bytes | Path:
        """合成语音。默认返回完整 WAV 字节；``out_wav`` 给定则写入该路径并返回 ``Path``。

        兼容旧调用 ``synthesize(text, out_wav_path)``：若第二位置参数是路径（str/PathLike）
        且未显式给出 ``out_wav``，则视为输出路径。
        """
        if isinstance(pitch, (str, os.PathLike)) and out_wav is None:
            out_wav = pitch
            pitch = 0.0
        cleaned = clean_text(text) if clean else str(text or "").strip()
        if not cleaned:
            raise ValueError("文本清理后为空，无法合成语音")
        pitch_value = _validate_pitch(pitch)
        rate_value = self._rate if rate is None else _validate_rate(rate)
        wav_bytes = self._synthesize_wav_bytes(cleaned, pitch_value, rate_value)
        if out_wav is not None:
            return _atomic_write_bytes(Path(out_wav), wav_bytes)
        return wav_bytes

    def write_wav(
        self,
        text: str,
        path: str | os.PathLike[str],
        *,
        pitch: float = 0.0,
        rate: float | None = None,
    ) -> Path:
        """合成并原子写入 ``path``，返回 ``Path``。"""
        result = self.synthesize(text, pitch=pitch, rate=rate, out_wav=path)
        # out_wav 不为 None 时必为 Path
        return Path(result)

    def synthesize_pcm16(self, text: str, pitch: float = 0.0, rate: float | None = None) -> tuple[bytes, int]:
        """返回 ``(pcm_s16le_mono_bytes, sample_rate)``，供直接送 sounddevice 等低延迟播放。"""
        cleaned = clean_text(text)
        if not cleaned:
            raise ValueError("文本清理后为空，无法合成语音")
        pitch_value = _validate_pitch(pitch)
        rate_value = self._rate if rate is None else _validate_rate(rate)
        wav_bytes = self._synthesize_wav_bytes(cleaned, pitch_value, rate_value)
        return _decode_wav16_mono(wav_bytes, "TTS")


# 兼容旧接口名（任务书早期描述的 PiperTTS）。
PiperTTS = LocalTTS
