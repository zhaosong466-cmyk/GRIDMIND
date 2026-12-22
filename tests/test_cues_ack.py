from __future__ import annotations

import asyncio
import io
import queue
import threading
import time
import wave
from pathlib import Path

import numpy as np

from pitwall.audio import online_chime
from pitwall.audio.engine import AudioEngine
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets, session_data, wrap, UID


def test_telemetry_online_cue_is_distinct_original_tone() -> None:
    wav = online_chime.synthesize_bytes(volume=0.72)
    with wave.open(io.BytesIO(wav), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getframerate() == 48000
        dur = w.getnframes() / w.getframerate()
        assert 0.35 < dur < 0.70
        samples = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    peak = int(np.max(np.abs(samples)))
    assert 1000 < peak < 12000  # audible but gentle; never clipped
    silence = np.frombuffer(online_chime.synthesize_bytes(volume=0.0)[44:], dtype="<i2")
    assert not silence.any()


def test_telemetry_online_cue_once_per_session_and_after_reconnect(tmp_path: Path) -> None:
    class FakeAudio:
        def __init__(self) -> None:
            self.calls = 0
        def play_telemetry_cue(self) -> None:
            self.calls += 1
    cfg = Config(tmp_path / "config.json")
    fake = FakeAudio()
    svc = EngineerService(cfg, RaceState(), audio=fake, mock=True)
    pkt = full_packets()[0]
    svc.consume_parsed_packet(pkt)
    assert fake.calls == 1
    svc.consume_parsed_packet(pkt)
    assert fake.calls == 1  # no repeated chime for every datagram
    svc.consume_parsed_packet(wrap(1, session_data(), UID + 1))
    assert fake.calls == 2  # new session/online transition
    svc._telemetry_online = False  # simulated timeout/reconnect
    svc._online_session_uid = None
    svc.consume_parsed_packet(wrap(1, session_data(), UID + 1))
    assert fake.calls == 3


def test_preview_registers_online_cue(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("radio_chime_volume", 0.5)
    engine = AudioEngine(cfg)
    res = engine.preview_chime("telemetry_online")
    assert res["ok"] and "遥测上线" in res["message"]
    kind, payload, _seq = engine._play_q.get_nowait()
    assert kind == "chime_preview" and payload == "telemetry_online"
    assert cfg.get("telemetry_online_cue_enabled") is True


def test_voice_ack_enqueued_before_answer_speech_and_not_cancelled(tmp_path: Path) -> None:
    class RecordingAudio:
        def __init__(self) -> None:
            self.events: list[tuple] = []
        def status(self):
            return {"speaking": False, "listening": False, "level": 0.0, "engine_state": "ready"}
        def set_speech_token(self, token: int):
            self.events.append(("set_token", token))
        def cancel_speech(self):
            self.events.append(("cancel",))
        def enqueue_ack(self):
            self.events.append(("ack",))
        def enqueue_speech(self, text: str, token: int):
            self.events.append(("speech", text, token))

    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("tts_enabled", True)
        cfg.set_runtime("proactive_enabled", False)
        cfg.set_runtime("gear", "standard")
        state = RaceState()
        for pkt in full_packets(lap=10, total_laps=58):
            state.apply(pkt)
        fake = RecordingAudio()
        svc = EngineerService(cfg, state, audio=fake, mock=True)
        await svc.start()
        try:
            # Voice transcript triggers pre-synthesized ack; answer streams as separate speech events later.
            await svc.on_transcript("现在进站的话出站交通怎么样？")
            first_speech_at_ack = None
            for _ in range(300):
                if first_speech_at_ack is None and any(e[0] == "speech" for e in fake.events):
                    first_speech_at_ack = True
                if svc._current_task is None:
                    break
                await asyncio.sleep(0.01)
            names = [e[0] for e in fake.events]
            assert names.count("ack") == 1
            ack_i = names.index("ack")
            speech_i = names.index("speech")
            assert ack_i < speech_i, fake.events
            # Starting the answer must never cancel the ack sitting ahead of its TTS queue.
            assert "cancel" not in names[ack_i:], fake.events[ack_i:]
            # Direct typed question does not play the voice acknowledgement.
            before = names.count("ack")
            await svc.submit_text("你好，简单说一下", source="text")
            for _ in range(300):
                if svc._current_task is None:
                    break
                await asyncio.sleep(0.01)
            assert [e[0] for e in fake.events].count("ack") == before
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_playback_worker_plays_ack_then_all_answer_tts_in_order(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("tts_enabled", True)
    engine = AudioEngine(cfg)
    # Tiny pre-synthesized acknowledgement clip (10 samples) and a stub TTS for answer chunks.
    engine._ack_pcm = (np.ones(10, dtype=np.float32), 48000)

    def wav(n: int) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b"\x00\x08" * n)
        return buf.getvalue()

    class FakeTTS:
        def __init__(self): self.calls = 0
        def synthesize(self, text, rate=None):
            self.calls += 1
            return wav(100 + 10 * self.calls)
    engine._tts = FakeTTS(); engine._tts_available = True
    played: list[int] = []; checks: list[bool] = []

    def fake_play(pcm, sr, keep_going, gain=1.0):
        # Simulate blocking playback; no automatic cancel should ever stop the clip.
        for _ in range(3):
            time.sleep(0.004)
            assert keep_going()
        checks.append(True); played.append(len(pcm))

    engine._play_pcm = fake_play  # type: ignore[method-assign]
    engine._cancel_seq = 0
    engine.set_speech_token(1)
    engine.enqueue_ack()
    engine.enqueue_speech("第一段回答。", 1)
    engine.enqueue_speech("第二段回答。", 1)
    worker = threading.Thread(target=engine._playback_loop, daemon=True)
    worker.start()
    for _ in range(200):
        if len(played) >= 3:
            break
        time.sleep(0.01)
    engine._closing = True
    engine._play_q.put(("stop", None, None))
    worker.join(timeout=1.5)
    # ack = 10 samples; answer chunks = 110 and 120 samples; FIFO sequential, none cut.
    assert played == [10, 110, 120], played
    assert checks == [True, True, True]
    assert engine._tts.calls == 2


def test_ack_clip_is_pre_synthesized_from_local_tts(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    engine = AudioEngine(cfg)
    engine._init_tts()
    if not engine._tts_available:
        return
    engine._prepare_ack_clip()
    if engine._ack_pcm is None:
        return  # local model files are not distributed with the public source tree
    pcm, sr = engine._ack_pcm
    assert sr > 0 and 0.7 < len(pcm) / sr < 4.0
    assert float(np.max(np.abs(pcm))) > 0.01
