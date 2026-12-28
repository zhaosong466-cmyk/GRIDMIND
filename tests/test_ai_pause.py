from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from pitwall import service as service_mod
from pitwall.career import CareerStore
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from pitwall.vision import VisionService


class _FakeAudio:
    def __init__(self) -> None:
        self.cancelled = 0
        self.acks = 0
        self.spoken: list[str] = []

    def set_speech_token(self, token: int) -> None:
        pass

    def cancel_speech(self) -> None:
        self.cancelled += 1

    def enqueue_ack(self) -> None:
        self.acks += 1

    def enqueue_speech(self, piece: str, generation: int) -> None:
        self.spoken.append(piece)


class _FakeClient:
    calls: list[str] = []
    mode = "hang"

    def __init__(self, settings: Any) -> None:
        self.settings = settings

    async def complete(self, *args: Any, **kwargs: Any) -> str:
        _FakeClient.calls.append("complete")
        return "pong"

    async def stream(self, *args: Any, **kwargs: Any):
        _FakeClient.calls.append("stream")
        if _FakeClient.mode == "hang":
            yield "正在"
            await asyncio.Event().wait()
        else:
            yield "已恢复回答"


def test_ai_pause_default_persists_and_is_boolean(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    assert cfg.get("ai_paused") is False
    changed = cfg.update({"ai_paused": "true"})
    assert changed["ai_paused"] is True
    assert Config(tmp_path / "config.json").get("ai_paused") is True
    changed = cfg.update({"ai_paused": 0})
    assert changed["ai_paused"] is False
    assert Config(tmp_path / "config.json").get("ai_paused") is False


def test_pause_cancels_inflight_generation_and_blocks_all_service_api_calls(tmp_path: Path, monkeypatch) -> None:
    _FakeClient.calls = []
    _FakeClient.mode = "hang"
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _FakeClient)

    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("llm_base_url", "https://api.deepseek.com")
        cfg.set_runtime("llm_model", "test-model")
        cfg.set_runtime("llm_api_key", "sk-test-pause")
        cfg.set_runtime("tts_enabled", True)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
        await svc.start()
        try:
            assert svc.ui_state()["ai"]["paused"] is False
            await svc.submit_text("暂停前的提问", source="text")
            for _ in range(100):
                if _FakeClient.calls:
                    break
                await asyncio.sleep(0.01)
            assert _FakeClient.calls == ["stream"]
            active_id = svc._active_message_id  # noqa: SLF001
            assert active_id
            settings, err = await svc.update_settings({"ai_paused": True})
            assert err is None and settings is not None and settings["ai_paused"] is True
            assert svc.ai_paused() is True
            for _ in range(60):
                await asyncio.sleep(0.01)
                if svc._current_task is None:
                    break
            msg = next(m for m in svc.messages if m["id"] == active_id)
            assert msg["pending"] is False and msg.get("interrupted") is True
            assert "AI" in msg["text"] and "暂停" in msg["text"] and "取消" in msg["text"]
            assert audio.cancelled > 0
            ui = svc.ui_state()["ai"]
            assert ui["paused"] is True and ui["ready"] is False and ui["status"] == "已暂停"
            assert ui["api_ready"] is True

            calls_before = len(_FakeClient.calls)
            acks_before = audio.acks
            # New chat input is visibly rejected locally: no model/API call, no ack, no TTS.
            await svc.submit_text("暂停后的提问", source="text", ack=True)
            assert len(_FakeClient.calls) == calls_before
            assert audio.acks == acks_before
            assert any(m.get("role") == "user" and m.get("text") == "暂停后的提问" for m in svc.messages)
            assert "已手动暂停" in svc.messages[-1]["text"] and "没有发送给模型" in svc.messages[-1]["text"]
            # Connection test and style trial are also blocked before any request.
            assert "暂停" in (await svc.test_api())["message"]
            trial = await svc.preview_style_trial("gp_lambiase", None)
            assert trial["ok"] is False and "暂停" in trial["message"]
            # Proactive/direct generation cannot start while paused even with queued candidates.
            await svc._start_generation(kind="proactive", user_text=None)  # noqa: SLF001
            assert svc._current_task is None and len(_FakeClient.calls) == calls_before
            svc._direct_pending.append({"id": "dp", "t": time.time(), "detail": "本地计时测试", "label": "计时", "priority": "high"})  # noqa: SLF001
            await svc._deliver_direct_announcement()  # noqa: SLF001
            assert svc._current_task is None  # noqa: SLF001
            svc._record_triggers([{"id": "paused-trigger", "t": time.time(), "detail": "测试触发", "label": "燃油提醒", "priority": "high"}])  # noqa: SLF001
            assert not svc._pending_triggers  # noqa: SLF001
            assert any(e["id"] == "paused-trigger" for e in svc.events)

            # Resume: old pending work is not replayed, new chat reaches the API again.
            _settings, err = await svc.update_settings({"ai_paused": False})
            assert err is None and svc.ai_paused() is False
            assert "AI 已恢复" in svc.messages[-1]["text"]
            ui = svc.ui_state()["ai"]
            assert ui["paused"] is False and ui["ready"] is True and ui["status"] == "已就绪"
            _FakeClient.mode = "reply"
            calls_before = len(_FakeClient.calls)
            await svc.submit_text("恢复后的提问", source="text")
            for _ in range(120):
                await asyncio.sleep(0.01)
                if svc._current_task is None and any(
                    m.get("role") == "assistant" and m.get("text") == "已恢复回答" and not m.get("pending")
                    for m in svc.messages
                ):
                    break
            assert len(_FakeClient.calls) == calls_before + 1
            assert any(m.get("text") == "已恢复回答" and not m.get("pending") for m in svc.messages)
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_pause_blocks_and_cancels_vision_jobs(tmp_path: Path) -> None:
    cfg = Config(tmp_path / "config.json")
    cfg.update({"llm_base_url": "https://api.deepseek.com", "llm_api_key": "sk-vision-pause", "llm_model": "vision-test"})
    store = CareerStore(
        careers_dir=tmp_path / "careers", index_path=tmp_path / "careers/index.json",
        evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=tmp_path / "config.json",
    )
    drv = store.create_driver("Pause Driver")
    season = store.add_season(drv["driver_id"], {"year": "2025", "label": "2025"})
    vis = VisionService(cfg, store)
    cfg.update({"ai_paused": True})
    ok, msg = vis.ready()
    assert ok is False and "暂停" in msg

    async def run() -> None:
        # Paused at submit: job errors immediately, no API work scheduled.
        img = b"\x89PNG\r\n\x1a\nfake"
        att0 = store.register_attachment(drv["driver_id"], img, "p0.png", "image/png", "standings", season_id=season["id"])
        job0 = await vis.create_job(driver_id=drv["driver_id"], season_id=season["id"], doc_type="standings", round_id=None,
                                    attachments=[att0], images=[{"data": img, "mime": "image/png"}])
        assert job0["status"] == "error" and "暂停" in job0["message"] and not vis._tasks  # noqa: SLF001

        # In-flight job cancelled on pause: running task is aborted and never commits.
        cfg.update({"ai_paused": False})
        started = asyncio.Event()
        vis2 = VisionService(cfg, store)

        async def hanging_call(messages, client, doc_type):
            started.set()
            await asyncio.Event().wait()

        vis2._call_once = hanging_call  # type: ignore[method-assign]
        att1 = store.register_attachment(drv["driver_id"], img, "p1.png", "image/png", "standings", season_id=season["id"])
        job1 = await vis2.create_job(driver_id=drv["driver_id"], season_id=season["id"], doc_type="standings", round_id=None,
                                     attachments=[att1], images=[{"data": img, "mime": "image/png"}])
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert job1["status"] == "running"
        cfg.update({"ai_paused": True})
        vis2.cancel_all()
        await asyncio.sleep(0.05)
        current = vis2.get_job(job1["id"])
        assert current["status"] == "error" and "暂停" in current["message"]
        assert not vis2._tasks  # noqa: SLF001
        assert not vis2.get_job(job1["id"]).get("result")

    asyncio.run(run())


def test_pause_blocks_cloud_asr_fallback_but_local_asr_is_not_an_api(tmp_path: Path) -> None:
    from pitwall.audio.engine import AudioEngine

    cfg = Config(tmp_path / "config.json")
    cfg.update({
        "ai_paused": True, "cloud_asr_enabled": True, "cloud_asr_base_url": "https://api.example.invalid/v1",
        "cloud_asr_model": "whisper-test", "cloud_asr_api_key": "sk-never-send",
    })
    eng = AudioEngine(cfg)
    try:
        # Cloud transcription entrypoint refuses before importing/contacting HTTP.
        try:
            eng._cloud_transcribe(b"\x00\x00" * 1600, 16000)  # noqa: SLF001
            raise AssertionError("cloud ASR must be blocked while paused")
        except RuntimeError as exc:
            assert "暂停" in str(exc) and "云端" in str(exc)
        assert eng.config.get("ai_paused") is True
    finally:
        eng.shutdown()


def test_http_action_toggles_pause_and_state_reports_it(tmp_path: Path) -> None:
    from aiohttp import ClientSession
    from test_http_security import _fixture

    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        headers = {"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}
        async with ClientSession() as session:
            async with session.post(f"{origin}/api/action", data=json.dumps({"action": "set_ai_paused", "paused": True}), headers=headers) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True and data["paused"] is True and "暂停" in data["message"]
            assert srv.config.get("ai_paused") is True and srv.service.ui_state()["ai"]["paused"] is True
            async with session.post(f"{origin}/api/action", data=json.dumps({"action": "set_ai_paused", "paused": False}), headers=headers) as resp:
                data = await resp.json()
                assert resp.status == 200 and data["ok"] is True and data["paused"] is False
            assert srv.config.get("ai_paused") is False and srv.service.ui_state()["ai"]["paused"] is False
        await server.close()

    asyncio.run(run())
