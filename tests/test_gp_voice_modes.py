from __future__ import annotations

import asyncio
import io
import json
import wave
from argparse import Namespace
from pathlib import Path

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer

from pitwall import gp_voice
from pitwall.config import Config
from pitwall.main import GridMindServer
from pitwall.service import EngineerService, _append_spoken_piece, _pop_speakable
from pitwall.styles import STYLE_REGISTRY, build_style_block, get_style, normalize_style_id
from pitwall.telemetry.state import RaceState


def test_registry_has_four_switchable_modes(tmp_path: Path) -> None:
    expected = {
        "default": "tts_prompt",
        "gp_lambiase": "tts_prompt",
        "original_english": "english_original",
        "gp_audio_replay": "gp_audio_replay",
    }
    for sid, kind in expected.items():
        assert sid in STYLE_REGISTRY and get_style(sid).kind == kind
    assert normalize_style_id("nope") == "default"
    cfg = Config(tmp_path / "c.json")
    cfg.update({"dialogue_style": "gp_audio_replay"})
    assert Config(tmp_path / "c.json").get("dialogue_style") == "gp_audio_replay"
    cfg.update({"dialogue_style": "original_english"})
    assert Config(tmp_path / "c.json").get("dialogue_style") == "original_english"
    # Original English overlay produces non-empty style block; replay mode does not inject TTS prompt
    assert "English-only" in build_style_block("original_english", user_text="hi")
    assert build_style_block("gp_audio_replay", user_text="进站") == ""


def test_english_sentence_splitting_keeps_decimals_intact() -> None:
    pieces, rest = _pop_speakable("Gap is 1.5 seconds to Piastri. Push now, box box on this lap. Keep going", flush=True)
    assert pieces == ["Gap is 1.5 seconds to Piastri.", "Push now, box box on this lap.", "Keep going"]
    assert rest == ""
    # Chinese punctuation path unchanged
    p2, _ = _pop_speakable("收到，窗口干净。这圈进。", flush=False)
    assert p2 and p2[0].endswith("。")
    # Streaming concatenation keeps space between English sentences, no space before CJK
    assert _append_spoken_piece("Stay out.", "Ideal stop is lap 24.") == "Stay out. Ideal stop is lap 24."
    assert _append_spoken_piece("收到。", "窗口干净。") == "收到。窗口干净。"
    assert _append_spoken_piece("Box this lap.", "进站吧") == "Box this lap.进站吧"


def test_voice_pack_files_and_wav_assembly() -> None:
    pack = gp_voice.load_pack()
    assert pack["total_count"] == 21
    total_mp3_bytes = sum(p.stat().st_size for p in gp_voice.VOICE_DIR.glob("*.mp3"))
    assert total_mp3_bytes < 5 * 1024 * 1024  # bundle stays lightweight

    wav_bytes, dur_s, valid_ids = gp_voice.build_combined_wav(["box_understood", "push_free_now"], max_clips=3)
    assert valid_ids == ["box_understood", "push_free_now"]
    with wave.open(io.BytesIO(wav_bytes), "rb") as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
        secs = w.getnframes() / w.getframerate()
        assert secs > 1.5 and abs(secs - dur_s) < 0.1

    # Path traversal / unknown IDs rejected
    assert gp_voice.clip_mp3_path("../../config") is None
    assert gp_voice.clip_mp3_path("..") is None
    try:
        gp_voice.build_combined_wav(["does_not_exist"])
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_local_selection_and_ai_json_parsing() -> None:
    ids = gp_voice.local_select("现在进站抢 undercut 怎么样？", None, None, max_clips=2)
    assert "box_understood" in ids and len(ids) <= 2
    assert "vsc_ending_dash" in gp_voice.local_select("VSC 马上结束了", None, None)
    assert "box_red_flag" in gp_voice.local_select("红旗了怎么办", None, None)
    assert "praise_pole" in gp_voice.local_select("我们拿到杆位了", None, None)
    assert "box_understood" in gp_voice.local_select("", {"label": "进站窗口", "detail": "策略检查"}, None)

    parsed, intent = gp_voice.parse_ai_clip_selection(
        '前言 {"clip_ids": ["box_understood", "fake_id", "box_understood", "push_free_now"], "intent_zh": "窗口干净直接进"} 后记'
    )
    assert parsed == ["box_understood", "push_free_now"] and intent == "窗口干净直接进"
    for bad in ("not json", '{"clip_ids": ["nope"]}'):
        try:
            gp_voice.parse_ai_clip_selection(bad)
            raise AssertionError("expected ValueError")
        except (ValueError, json.JSONDecodeError):
            pass


class FakeAudioEngine:
    def __init__(self) -> None:
        self.clip_plays: list[bytes] = []
        self.tts_spoken: list[str] = []
        self._cancel_seq = 0

    def play_clip_wav(self, wav_bytes: bytes, token=None) -> dict:
        self.clip_plays.append(wav_bytes)
        return {"ok": True, "message": "playing clips"}

    def enqueue_speech(self, text: str, generation) -> None:
        self.tts_spoken.append(text)

    def cancel_speech(self) -> None:
        self._cancel_seq += 1

    def set_speech_token(self, token: int) -> None:
        pass

    def status(self) -> dict:
        return {"speaking": False, "listening": False}


async def _wait_idle(svc: EngineerService, timeout_s: float = 5.0) -> None:
    t = svc._current_task
    if t is not None:
        await asyncio.wait_for(t, timeout=timeout_s)
    # allow finally to settle
    await asyncio.sleep(0.02)


def test_replay_mode_plays_clips_without_tts_overlap(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = Config(tmp_path / "cfg.json")
        cfg.update({"dialogue_style": "gp_audio_replay"})
        audio = FakeAudioEngine()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        svc.consume_parsed_packet  # service ready

        await svc.submit_text("现在要不要进站抢 undercut？")
        await _wait_idle(svc)
        # Chinese explanation must NEVER be sent to TTS, or it overlaps GP's real voice
        assert audio.tts_spoken == []
        assert len(audio.clip_plays) == 1
        assert audio.clip_plays[0][:4] == b"RIFF"

        replies = [m for m in svc.messages if m.get("role") == "assistant"]
        assert replies and not replies[-1].get("pending")
        meta = replies[-1]["meta"]
        assert meta.get("dialogue_style") == "gp_audio_replay"
        assert len(meta.get("gp_clip_ids", [])) >= 1
        assert "原声" in replies[-1]["text"]

        # Replay endpoint service call plays again
        res = await svc.replay_gp_clips(meta["gp_clip_ids"])
        assert res["ok"] is True and len(audio.clip_plays) == 2

        # original_english in mock returns English simulated text, no Chinese chars in reply text
        cfg.update({"dialogue_style": "original_english"})
        trial = await svc.preview_style_trial("original_english", "Should we pit now?")
        assert trial["ok"] and not trial["simulated"] or trial["text"]
        assert trial["simulated"] is True and trial["text"].isascii()
    asyncio.run(run())


def test_gp_voice_http_and_cross_site_guard(tmp_path: Path) -> None:
    async def run() -> None:
        srv = GridMindServer.__new__(GridMindServer)
        srv.args = Namespace(host="127.0.0.1", port=0)
        srv.port = 0
        cfg = Config(tmp_path / "http.json")
        placeholder = "unit-test-placeholder-not-a-real-credential"
        cfg.update({"llm_api_key": placeholder})
        srv.config = cfg
        audio = FakeAudioEngine()
        srv.service = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        srv.audio = audio
        srv.ws_clients = set()
        srv.runner = None
        await srv._setup_http()
        origin = f"http://127.0.0.1:{srv.port}"
        good = {"Origin": origin, "Content-Type": "application/json"}
        try:
            async with ClientSession() as s:
                async with s.get(f"{origin}/api/gp-voice") as r:
                    assert r.status == 200
                    d = await r.json()
                    assert d["count"] == 21 and placeholder not in json.dumps(d)
                    first_id = d["clips"][0]["id"]

                async with s.get(f"{origin}/api/gp-voice/audio/{first_id}") as r:
                    assert r.status == 200 and r.content_type == "audio/mpeg"
                    body = await r.read()
                    assert len(body) > 2000

                # Path traversal blocked by route / validation
                for bad_id in ("..%2F..%2Fdata%2Fconfig.json", "not-a-real-clip-id"):
                    async with s.get(f"{origin}/api/gp-voice/audio/{bad_id}") as r:
                        assert r.status in (400, 404)
                        assert b"RIFF" not in await r.read()

                # Cross-site and non-JSON replay rejected
                payload = json.dumps({"clip_ids": [first_id]})
                for headers, expected in [
                    ({"Origin": "https://evil.example", "Content-Type": "application/json"}, 403),
                    ({"Content-Type": "application/json"}, 403),
                    ({"Origin": origin, "Content-Type": "text/plain"}, 415),
                ]:
                    async with s.post(f"{origin}/api/gp-voice/replay", data=payload, headers=headers) as r:
                        assert r.status == expected
                assert audio.clip_plays == []

                # Same-origin replay plays on audio engine
                async with s.post(f"{origin}/api/gp-voice/replay", data=payload, headers=good) as r:
                    assert r.status == 200 and (await r.json())["ok"] is True
                assert len(audio.clip_plays) == 1

                # Switch to original_english through API persists
                async with s.post(f"{origin}/api/styles/select", data=json.dumps({"style_id": "original_english"}), headers=good) as r:
                    assert r.status == 200 and (await r.json())["active"] == "original_english"
        finally:
            await srv.runner.cleanup()
    asyncio.run(run())
