"""GRIDMIND 音频组件单元测试：原创提示音、文本清理、本地 TTS / ASR 的优雅降级。

只使用轻量合成输入与本地依赖；真实 Piper 合成仅在默认模型与依赖就绪时运行一次短句，
真实 Whisper 模型识别不放在默认测试中（避免长耗时；由集成/冒烟步骤单独验证）。
"""

from __future__ import annotations

import array
import io
import math
import sys
import wave
from pathlib import Path

import pytest

# 允许直接 `pytest tests/test_audio_components.py`（无需安装项目包）。
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pitwall.audio import chime  # noqa: E402
from pitwall.audio.asr import (  # noqa: E402
    ASRError,
    ASRUnavailableError,
    LocalASR,
    _resample_to_16k,
    normalize_language,
    resolve_model_dir,
)
from pitwall.audio.tts import (  # noqa: E402
    DEFAULT_PIPER_DIR,
    LocalTTS,
    PiperTTS,
    TTSError,
    clean_text,
    discover_piper_model,
)


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _wav_info(data: bytes) -> dict:
    with wave.open(io.BytesIO(data), "rb") as reader:
        frames = reader.readframes(reader.getnframes())
        return {
            "channels": reader.getnchannels(),
            "sampwidth": reader.getsampwidth(),
            "sample_rate": reader.getframerate(),
            "frames": reader.getnframes(),
            "duration": reader.getnframes() / float(reader.getframerate()),
            "comptype": reader.getcomptype(),
            "samples": array.array("h", frames) if reader.getsampwidth() == 2 else None,
        }


def _file_wav_info(path: Path) -> dict:
    return _wav_info(Path(path).read_bytes())


def _stats(samples: array.array) -> tuple[float, float, int, float]:
    """返回 (峰值/满量程, RMS/满量程, 触及满幅的样本数, 直流均值)。"""
    scale = 32768.0
    peak = max(abs(v) for v in samples) / scale
    rms = math.sqrt(sum((v / scale) ** 2 for v in samples) / len(samples))
    clipped = sum(1 for v in samples if abs(v) >= 32767)
    mean = sum(samples) / (len(samples) * scale)
    return peak, rms, clipped, mean


def _goertzel_power(samples: array.array, sample_rate: int, frequency: float) -> float:
    """单频点能量（未归一化，仅用于相对比较）。"""
    w0 = 2.0 * math.pi * frequency / sample_rate
    c = 2.0 * math.cos(w0)
    s1 = 0.0
    s2 = 0.0
    for value in samples:
        s0 = value / 32768.0 + c * s1 - s2
        s2, s1 = s1, s0
    return s1 * s1 + s2 * s2 - c * s1 * s2


# ---------------------------------------------------------------------------
# 提示音 chime.py
# ---------------------------------------------------------------------------


def test_ensure_chime_files_writes_valid_safe_non_silent_wavs(tmp_path: Path) -> None:
    out_dir = tmp_path / "nested" / "chimes"
    paths = chime.ensure_chime_files(out_dir, volume=0.8)

    assert set(paths) == {"open", "close"}
    assert paths["open"] == out_dir / "radio_open.wav"
    assert paths["close"] == out_dir / "radio_close.wav"

    infos = {}
    for key in ("open", "close"):
        path = paths[key]
        assert isinstance(path, Path) and path.is_file()
        raw = path.read_bytes()
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WAVE"
        info = _wav_info(raw)
        assert info["comptype"] == "NONE"  # PCM
        assert info["channels"] == 1
        assert info["sampwidth"] == 2  # 16-bit
        assert info["sample_rate"] == 48000
        peak, rms, clipped, mean = _stats(info["samples"])
        # 非静音、非空、无削波、无直流偏移、首尾防爆音。
        assert rms > 0.02, f"{key} RMS 过低，可能静音"
        assert peak > 0.1
        assert clipped == 0
        assert abs(mean) < 5e-4
        assert abs(info["samples"][0]) <= 2 and abs(info["samples"][-1]) <= 2
        # 音量安全：默认 volume=0.8 的峰值应为 SAFE_PEAK*0.8 = 0.24，绝不超过 SAFE_PEAK。
        assert peak == pytest.approx(chime.SAFE_PEAK * 0.8, rel=0.02)
        assert peak <= chime.SAFE_PEAK + 1e-6
        assert chime.SAFE_PEAK <= 0.35
        infos[key] = info

    # 时长合理：开启约 0.30 s，结束约 0.16 s，开启明显更长。
    assert 0.22 <= infos["open"]["duration"] <= 0.45
    assert 0.08 <= infos["close"]["duration"] <= 0.22
    assert infos["open"]["duration"] > infos["close"]["duration"] * 1.5


def test_chime_bytes_are_deterministic_and_match_generated_files(tmp_path: Path) -> None:
    paths = chime.ensure_chime_files(tmp_path, volume=0.8)
    for kind, alias in (("open", "radio_open"), ("close", "radio_close")):
        first = chime.synthesize_bytes(kind, volume=0.8)
        second = chime.synthesize_bytes(alias, volume=0.8)
        assert isinstance(first, bytes) and first[:4] == b"RIFF"
        assert first == second  # 固定种子 -> 完全可复现
        assert first == paths[kind].read_bytes()  # 文件内容与内存合成一致
    assert chime.synthesize_bytes("open") != chime.synthesize_bytes("close")


def test_chime_volume_scales_linearly_with_safety_cap_and_zero_silence(tmp_path: Path) -> None:
    base = _wav_info(chime.synthesize_bytes("open", volume=0.4))
    loud = _wav_info(chime.synthesize_bytes("open", volume=0.8))
    full = _wav_info(chime.synthesize_bytes("open", volume=1.0))
    zero = _wav_info(chime.synthesize_bytes("open", volume=0.0))

    peak_base = max(abs(v) for v in base["samples"]) / 32768.0
    peak_loud = max(abs(v) for v in loud["samples"]) / 32768.0
    peak_full = max(abs(v) for v in full["samples"]) / 32768.0
    assert peak_loud == pytest.approx(peak_base * 2.0, rel=0.02)
    assert peak_full == pytest.approx(chime.SAFE_PEAK, rel=0.02)
    assert peak_full <= 0.30  # 满音量仍约 -10.5 dBFS，安全不刺耳
    assert peak_loud < peak_full

    # volume=0 仍是结构完整的合法 WAV（保持时长），但完全静音。
    assert zero["frames"] == base["frames"] > 0
    assert zero["sample_rate"] == 48000 and zero["channels"] == 1
    assert all(v == 0 for v in zero["samples"])

    # 再次 ensure 覆盖文件时新音量生效
    paths = chime.ensure_chime_files(tmp_path / "vol", volume=0.4)
    assert max(abs(v) for v in _file_wav_info(paths["open"])["samples"]) / 32768.0 == pytest.approx(peak_base, rel=0.02)


def test_chime_spectral_energy_is_clear_and_not_harsh() -> None:
    sample_rate = chime.SAMPLE_RATE
    open_samples = chime.synthesize_samples("open")
    close_samples = chime.synthesize_samples("close")
    assert len(open_samples) == round(chime.CHIME_DURATIONS["open"] * sample_rate)
    assert len(close_samples) == round(chime.CHIME_DURATIONS["close"] * sample_rate)

    # 三个上行音 D6/F#6/A6 的能量应显著高于 100 Hz 低频隆隆与 10 kHz 高频刺耳频段。
    open_spur = max(_goertzel_power(open_samples, sample_rate, f) for f in (80.0, 100.0, 9000.0, 10000.0))
    for freq in (1174.66, 1479.98, 1760.00):
        assert _goertzel_power(open_samples, sample_rate, freq) > open_spur * 50.0

    # 结束音 G6/D6 下行双音，同样集中在清亮的中高频段，不含刺耳高频。
    close_spur = max(_goertzel_power(close_samples, sample_rate, f) for f in (80.0, 100.0, 9000.0, 10000.0))
    for freq in (1567.98, 1174.66):
        assert _goertzel_power(close_samples, sample_rate, freq) > close_spur * 50.0
    # open 中不应出现 close 特有高音 G6 的强能量（区分两种提示音）
    assert _goertzel_power(open_samples, sample_rate, 1567.98) < _goertzel_power(open_samples, sample_rate, 1479.98) * 0.2


def test_chime_44100_sample_rate_and_parameter_validation(tmp_path: Path) -> None:
    info = _wav_info(chime.synthesize_bytes("close", volume=0.7, sample_rate=44100))
    assert info["sample_rate"] == 44100
    assert info["channels"] == 1 and info["sampwidth"] == 2
    assert info["duration"] == pytest.approx(chime.CHIME_DURATIONS["close"], abs=0.002)
    customized = tmp_path / "custom.wav"
    returned = chime.write_chime_wav(customized, "radio_close", volume=0.6, sample_rate=44100)
    assert returned == customized and customized.is_file()
    assert _file_wav_info(customized)["sample_rate"] == 44100

    for bad_kind in ("", "start", "unknown", None, 3):
        with pytest.raises(ValueError):
            chime.synthesize_bytes(bad_kind)  # type: ignore[arg-type]
    for bad_volume in (-0.1, 1.01, float("nan"), float("inf"), "loud", True):
        with pytest.raises(ValueError):
            chime.synthesize_bytes("open", volume=bad_volume)  # type: ignore[arg-type]
    for bad_rate in (22050, 0, -48000, 48000.5, True):
        with pytest.raises(ValueError):
            chime.synthesize_bytes("open", sample_rate=bad_rate)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        chime.ensure_chime_files(tmp_path / "bad", volume=1.5)


# ---------------------------------------------------------------------------
# 文本清理与 TTS tts.py
# ---------------------------------------------------------------------------


def test_clean_text_removes_markdown_links_emoji_and_speaks_units() -> None:
    raw = (
        "## 策略\n\n"
        "- **进站**：第 14 圈 [undercut](https://example.com/a?b=1) 😀\n"
        "- 差距 `0.8s`，轮胎寿命 ~78% → 先进站。"
    )
    out = clean_text(raw)
    assert isinstance(out, str) and out
    for forbidden in ("http", "example.com", "**", "`", "😀", "##", "[", "]"):
        assert forbidden not in out
    for expected in ("进站", "undercut", "第 14 圈", "0.8秒", "百分之78", "先进站"):
        assert expected in out

    assert "摄氏度" in clean_text("胎温 98℃，刹车 +120°C")
    assert "公里每小时" in clean_text("尾速 312 km/h")
    assert "米每秒" in clean_text("风速 5 m/s")
    assert "```" not in clean_text("前文\n```python\nprint('hidden')\n```\n后文")
    assert "hidden" not in clean_text("前文\n```python\nprint('hidden')\n```\n后文")
    assert "P1" in clean_text("**保持 P1**，不要冒进。")

    # 表格/引用/标题不应留下 Markdown 装饰符
    table = "| 圈 | 轮胎 |\n|---|---|\n| 12 | 软胎 |\n\n> 注意：ERS 还剩 40%。\n\n### 结论\n进站。"
    parsed = clean_text(table)
    for mark in ("|", "---", ">", "#"):
        assert mark not in parsed
    assert "ERS" in parsed and "百分之40" in parsed and "进站" in parsed
    # 中文标点后不留多余空格
    assert "圈， 轮胎" not in parsed

    assert clean_text("   \n\t") == ""
    assert clean_text("😀🎉⚠️") == ""
    assert clean_text("```\nonly code\n```") == ""
    assert clean_text(" 保持 P1。 ") == "保持 P1。"
    with pytest.raises(TypeError):
        clean_text(None)  # type: ignore[arg-type]


def test_tts_missing_model_reports_unavailable_and_raises_clear_error(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-model.onnx"
    tts = LocalTTS(config_path=missing, use_sapi_fallback=False)
    assert isinstance(tts, PiperTTS)
    ok, message = tts.available()
    assert ok is False
    assert isinstance(message, str) and message
    assert "不存在" in message or "模型" in message
    assert str(missing) in message

    with pytest.raises(TTSError) as excinfo:
        tts.synthesize("你好，请报告轮胎状态。")
    assert "不存在" in str(excinfo.value) or "Piper" in str(excinfo.value)
    assert tts.last_backend is None
    assert tts.last_error

    # 文本清理为空：这是调用方输入问题，与后端无关，直接 ValueError。
    with pytest.raises(ValueError):
        tts.synthesize("   \n")
    with pytest.raises(ValueError):
        tts.synthesize("```\ncode only\n```")
    with pytest.raises(TypeError):
        tts.synthesize(None)  # type: ignore[arg-type]


def test_tts_missing_voice_config_or_bad_config_is_reported(tmp_path: Path) -> None:
    model_only = tmp_path / "voice.onnx"
    model_only.write_bytes(b"not-a-real-model")
    tts = LocalTTS(model_path=model_only, use_sapi_fallback=False)
    ok, message = tts.available()
    assert ok is False
    assert "配置" in message or "JSON" in message

    bad_json = tmp_path / "broken.onnx.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    tts_bad = LocalTTS(config_path=bad_json, use_sapi_fallback=False)
    ok_bad, msg_bad = tts_bad.available()
    assert ok_bad is False and ("解析" in msg_bad or "配置" in msg_bad)

    no_model_dir = tmp_path / "empty_piper_dir"
    no_model_dir.mkdir()
    tts_dir = LocalTTS(config_path=no_model_dir, use_sapi_fallback=False)
    ok_dir, msg_dir = tts_dir.available()
    assert ok_dir is False and ("未找到" in msg_dir or "模型" in msg_dir)
    assert discover_piper_model(no_model_dir) is None
    assert discover_piper_model(tmp_path / "does_not_exist") is None


def test_tts_discovers_model_from_voice_config_directory_and_default(tmp_path: Path) -> None:
    voice_dir = tmp_path / "piper"
    voice_dir.mkdir()
    onnx = voice_dir / "zh_CN-huayan-medium.onnx"
    onnx.write_bytes(b"stub-model-not-loaded")
    voice_json = voice_dir / "zh_CN-huayan-medium.onnx.json"
    voice_json.write_text('{"audio": {"sample_rate": 22050}, "inference": {}, "phoneme_type": "espeak"}', encoding="utf-8")
    # 干扰项：另一个模型不应该优先于默认 huayan 模型
    (voice_dir / "aaa-other.onnx").write_bytes(b"other")
    (voice_dir / "aaa-other.onnx.json").write_text('{"audio": {"sample_rate": 16000}}', encoding="utf-8")

    assert discover_piper_model(voice_dir) == onnx
    default_onnx = DEFAULT_PIPER_DIR / "zh_CN-huayan-medium.onnx"
    assert discover_piper_model() == (default_onnx if default_onnx.is_file() else None)

    # 三种传参方式最终定位同一 onnx 与语音配置；available() 不加载模型。
    for tts in (
        LocalTTS(config_path=voice_json, use_sapi_fallback=False),
        LocalTTS(config_path=onnx, use_sapi_fallback=False),
        LocalTTS(config_path=voice_dir, use_sapi_fallback=False),
        LocalTTS(model_path=voice_dir, use_sapi_fallback=False),
    ):
        assert tts.model_path == onnx
        assert tts.voice_config_path == voice_json
        ok, message = tts.available()
        assert isinstance(ok, bool) and isinstance(message, str) and message
        assert tts._piper_voice is None  # 从未加载重模型

    # 应用级 JSON 配置中的 model_path 字段也能定位模型
    app_cfg = tmp_path / "app.json"
    app_cfg.write_text('{"model_path": "piper/zh_CN-huayan-medium.onnx", "rate": 1.1}', encoding="utf-8")
    tts_app = LocalTTS(config_path=app_cfg, use_sapi_fallback=False)
    assert tts_app.model_path == onnx and tts_app.voice_config_path == voice_json


def test_tts_rate_pitch_validation_and_no_network_auto_download(tmp_path: Path) -> None:
    for bad_rate in (0.2, 0.49, 2.01, 10, float("nan"), "fast", True, None):
        with pytest.raises(ValueError):
            LocalTTS(rate=bad_rate, use_sapi_fallback=False)  # type: ignore[arg-type]
    tts = LocalTTS(config_path=tmp_path / "missing.onnx", use_sapi_fallback=False, rate=1.25)
    assert tts.rate == 1.25
    tts.rate = 0.75
    assert tts.rate == 0.75
    with pytest.raises(ValueError):
        tts.rate = 3.5
    with pytest.raises(ValueError):
        LocalTTS(timeout=0, use_sapi_fallback=False)
    with pytest.raises(ValueError):
        tts.synthesize("有效文本", pitch=12.0)
    with pytest.raises(ValueError):
        tts.synthesize("有效文本", pitch=-7.0)
    with pytest.raises(ValueError):
        tts.synthesize("有效文本", rate=0.1)
    with pytest.raises(ValueError):
        tts.synthesize("有效文本", rate=2.5)
    # 缺失模型时多次探测不产生任何目录/下载副作用
    for _ in range(3):
        assert tts.available()[0] is False
    assert list(tmp_path.iterdir()) == []
    assert tts._piper_voice is None


def test_tts_sapi_fallback_when_piper_unavailable(tmp_path: Path) -> None:
    from pitwall.audio import tts as tts_module

    sapi_ok, sapi_msg = tts_module._sapi_status()
    if not sapi_ok:
        pytest.skip(f"当前环境 SAPI 回退不可用：{sapi_msg}")
    tts = LocalTTS(config_path=tmp_path / "missing.onnx")  # 默认允许 SAPI 回退
    ok, message = tts.available()
    assert ok is True, message
    assert "SAPI" in message
    wav = tts.synthesize("Box, box. Soft tyres on lap fourteen.", rate=1.1)
    assert isinstance(wav, bytes) and wav[:4] == b"RIFF"
    assert tts.last_backend == "sapi"
    assert "Piper" in (tts.last_error or "")
    info = _wav_info(wav)
    assert info["comptype"] == "NONE" and info["channels"] == 1 and info["sampwidth"] == 2
    assert info["sample_rate"] >= 16000 and info["duration"] > 0.3
    peak, rms, _, _ = _stats(info["samples"])
    assert rms > 0.005 and peak > 0.02 and peak <= 1.0

    # write_wav 与 synthesize_pcm16 对同一文本/语速应得到一致的采样率与长度。
    target = tmp_path / "out" / "speech.wav"
    written = tts.write_wav("Copy that. Box, box.", target, rate=1.2)
    assert written == target and target.is_file()
    written_info = _file_wav_info(target)
    assert written_info["channels"] == 1 and written_info["sampwidth"] == 2
    assert written_info["frames"] > 0
    assert tts.last_backend == "sapi"
    pcm, sample_rate = tts.synthesize_pcm16("Copy that. Box, box.", rate=1.2)
    assert isinstance(pcm, bytes) and len(pcm) > 2000 and len(pcm) % 2 == 0
    assert sample_rate == written_info["sample_rate"]
    assert len(pcm) == len(written_info["samples"]) * 2
    assert sample_rate >= 16000


def test_piper_real_synthesize_when_model_and_dependency_ready(tmp_path: Path) -> None:
    tts = LocalTTS()
    piper_ok, piper_msg = tts._piper_status()
    if not piper_ok:
        pytest.skip(f"Piper 本地模型或依赖尚未就绪：{piper_msg}")
    target = tmp_path / "piper_smoke.wav"
    started = __import__("time").perf_counter()
    returned = tts.synthesize("进站，换中性胎。进站窗口已经开启。", out_wav=target)
    elapsed = __import__("time").perf_counter() - started
    assert returned == target and target.is_file()
    assert tts.last_backend == "piper", tts.last_error
    info = _file_wav_info(target)
    assert info["comptype"] == "NONE" and info["channels"] == 1 and info["sampwidth"] == 2
    assert info["sample_rate"] >= 16000
    assert info["duration"] >= 0.4  # 短句应该有合理时长
    peak, rms, clipped, mean = _stats(info["samples"])
    # piper 默认对每句做峰值归一化（normalize_audio=True），因此峰值可达满幅 32767；
    # 这是合法峰值归一而非失真，只要求非静音、峰值未溢出。
    assert rms > 0.005 and peak > 0.02 and peak <= 1.0
    assert elapsed < 30.0


# ---------------------------------------------------------------------------
# 语音识别 asr.py（不加载真实模型）
# ---------------------------------------------------------------------------


def _make_fake_model_dir(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.bin").write_bytes(b"\x00" * 64)
    (directory / "config.json").write_text("{}", encoding="utf-8")
    (directory / "tokenizer.json").write_text("{}", encoding="utf-8")
    (directory / "vocabulary.txt").write_text("a\n", encoding="utf-8")
    return directory


def test_normalize_language() -> None:
    assert normalize_language("zh") == "zh"
    assert normalize_language("zh-CN") == "zh"
    assert normalize_language("zh_CN") == "zh"
    assert normalize_language("cmn") == "zh"
    assert normalize_language("en-US") == "en"
    assert normalize_language("JA") == "ja"
    for auto in (None, "", "  ", "auto", "AUTO", "auto "):
        assert normalize_language(auto) is None
    with pytest.raises(TypeError):
        normalize_language(123)  # type: ignore[arg-type]


def test_asr_missing_model_reports_unavailable_gracefully(tmp_path: Path) -> None:
    missing = tmp_path / "not-downloaded"
    cloud_cfg = {"enabled": False, "base_url": "https://example.invalid", "api_key": "should-not-be-used"}
    asr = LocalASR(missing, compute_type="int8", language="zh", device="cpu", cloud_config=cloud_cfg)
    assert asr.is_loaded is False
    assert asr.model_path is None
    assert asr.available()[0] is False
    ok, message = asr.available()
    assert ok is False and isinstance(message, str) and message
    assert "不存在" in message or "未找到" in message
    assert "下载" in message  # 明确不会自动联网下载
    assert not missing.exists()  # 构造/探测不会创建目录或下载
    assert asr.cloud_config is cloud_cfg  # 仅保存，不联网

    with pytest.raises(ASRUnavailableError):
        asr.load()
    with pytest.raises(ASRUnavailableError):
        asr.resolve_model_dir()
    with pytest.raises(ASRError):  # 子类关系
        asr.transcribe_pcm16(b"\x00\x00" * 1600)
    with pytest.raises(ASRUnavailableError):
        asr.transcribe_samples([0.0] * 1600, sample_rate=16000)
    with pytest.raises(FileNotFoundError):
        asr.transcribe_file(tmp_path / "missing.wav")

    # 空音频直接返回空串（不触发加载）；错误参数在加载前被拒绝。
    assert asr.transcribe_pcm16(b"") == ""
    assert asr.transcribe_samples([], sample_rate=16000) == ""
    with pytest.raises(ValueError):
        asr.transcribe_pcm16(b"\x00\x01\x02")  # 奇数长度
    with pytest.raises(TypeError):
        asr.transcribe_pcm16("not-bytes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        asr.transcribe_samples([0.0] * 16, sample_rate=0)
    with pytest.raises(ValueError):
        LocalASR(missing, beam_size=0)
    with pytest.raises(ValueError):
        LocalASR(missing, cpu_threads=-1)
    with pytest.raises(ValueError):
        LocalASR(missing, compute_type="")
    with pytest.raises(ValueError):
        LocalASR(missing, device="")

    # 空文件返回 ""，目录报错
    empty_file = tmp_path / "empty.wav"
    empty_file.write_bytes(b"")
    assert asr.transcribe_file(empty_file) == ""
    with pytest.raises(IsADirectoryError):
        asr.transcribe_file(tmp_path)


def test_asr_incomplete_model_dir_is_detected(tmp_path: Path) -> None:
    incomplete = tmp_path / "small"
    incomplete.mkdir()
    (incomplete / "config.json").write_text("{}", encoding="utf-8")
    (incomplete / "model.bin").write_bytes(b"")  # 下载未完成
    with pytest.raises(ASRUnavailableError) as excinfo:
        resolve_model_dir(incomplete)
    assert "不完整" in str(excinfo.value)
    asr = LocalASR(incomplete)
    ok, message = asr.available()
    assert ok is False
    assert "不完整" in message or "下载" in message
    with pytest.raises(ASRUnavailableError):
        asr.load()
    assert asr.is_loaded is False
    assert not (incomplete / "__pycache__").exists()


def test_asr_resolves_direct_nested_and_huggingface_cache_layouts(tmp_path: Path) -> None:
    direct = _make_fake_model_dir(tmp_path / "whisper_direct")
    assert resolve_model_dir(direct) == direct
    assert resolve_model_dir(direct / "model.bin") == direct

    root = tmp_path / "whisper_root"
    nested = _make_fake_model_dir(root / "small")
    assert resolve_model_dir(root) == nested
    assert resolve_model_dir(root / "small") == nested

    hf_root = tmp_path / "hf_cache"
    hub = hf_root / "hub"
    snapshot = _make_fake_model_dir(
        hub / "models--Systran--faster-whisper-small" / "snapshots" / "0123456789abcdef"
    )
    assert resolve_model_dir(hf_root) == snapshot
    assert resolve_model_dir(hf_root / "hub") == snapshot
    assert resolve_model_dir(hub / "models--Systran--faster-whisper-small") == snapshot

    # 多个模型时优先 small；vocabulary.json 也可识别
    multi = tmp_path / "multi"
    _make_fake_model_dir(multi / "base")
    alt_small = multi / "small"
    alt_small.mkdir(parents=True)
    (alt_small / "model.bin").write_bytes(b"\x01" * 8)
    (alt_small / "config.json").write_text("{}", encoding="utf-8")
    (alt_small / "tokenizer.json").write_text("{}", encoding="utf-8")
    (alt_small / "vocabulary.json").write_text("{}", encoding="utf-8")
    assert resolve_model_dir(multi) == alt_small

    empty = tmp_path / "empty_models"
    empty.mkdir()
    with pytest.raises(ASRUnavailableError):
        resolve_model_dir(empty)
    with pytest.raises(ASRUnavailableError):
        resolve_model_dir(tmp_path / "nope")

    # LocalASR 构造/available 不加载权重
    asr = LocalASR(multi, compute_type="int8", language="auto")
    assert asr.is_loaded is False
    ok, message = asr.available()
    assert isinstance(ok, bool) and isinstance(message, str) and message
    assert asr.is_loaded is False
    assert asr.model_path == alt_small


def test_asr_resample_to_16k_lengths_and_dc_preservation() -> None:
    pytest.importorskip("numpy")
    import numpy as np

    constant = np.full(4800, 0.25, dtype=np.float32)
    down48 = _resample_to_16k(constant, 48000)
    assert down48.dtype == np.float32
    assert down48.size == 1600
    assert np.allclose(down48, 0.25, atol=1e-5)

    up8 = _resample_to_16k(np.full(8000, 0.5, dtype=np.float32), 8000)
    assert up8.size == 16000
    assert np.allclose(up8, 0.5, atol=1e-3)

    down441 = _resample_to_16k(np.zeros(44100, dtype=np.float32), 44100)
    assert down441.size == 16000

    already = np.arange(16000, dtype=np.float32) / 32000.0
    same = _resample_to_16k(already, 16000)
    assert np.array_equal(same, already)

    empty = _resample_to_16k(np.zeros(0, dtype=np.float32), 48000)
    assert empty.size == 0
    with pytest.raises(ValueError):
        _resample_to_16k(already, 0)
    with pytest.raises(ValueError):
        _resample_to_16k(np.zeros((2, 2), dtype=np.float32), 16000)
