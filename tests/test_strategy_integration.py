from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from pitwall import service as service_mod
from pitwall.config import Config
from pitwall.main import GridMindServer, _ObservedStrategyStore
from pitwall.service import EngineerService
from pitwall.strategy import StrategyStore
from pitwall.telemetry.state import RaceState
from test_state_service import feed, full_packets


class _Audio:
    def __init__(self) -> None:
        self.speaking = False
        self.chimes = 0
        self.notices: list[str] = []
        self.spoken: list[str] = []

    def set_speech_token(self, token: int) -> None:
        pass

    def cancel_speech(self) -> None:
        self.speaking = False

    def enqueue_ack(self) -> None:
        pass

    def enqueue_speech(self, piece: str, generation: int) -> None:
        self.spoken.append(piece)
        self.speaking = True

    def enqueue_strategy_saved_chime(self) -> bool:
        self.chimes += 1
        return True

    def enqueue_notice(self, text: str) -> dict[str, Any]:
        self.notices.append(text)
        return {"ok": True, "message": "queued"}

    def status(self) -> dict[str, Any]:
        return {"speaking": self.speaking, "listening": False, "level": 0.0}


class _ScriptedClient:
    replies: list[list[str]] = []
    calls: list[list[dict[str, str]]] = []

    def __init__(self, settings: Any) -> None:
        pass

    async def complete(self, *args: Any, **kwargs: Any) -> str:
        return "ok"

    async def stream(self, messages: list[dict[str, str]], **kwargs: Any):
        _ScriptedClient.calls.append(messages)
        reply = _ScriptedClient.replies[len(_ScriptedClient.calls) - 1]
        for chunk in reply:
            yield chunk


def _cfg(tmp_path: Path, **runtime: Any) -> Config:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("llm_base_url", "https://api.deepseek.com")
    cfg.set_runtime("llm_model", "scripted-model")
    cfg.set_runtime("llm_api_key", "sk-test-strategy")
    cfg.set_runtime("dialogue_style", "default")
    cfg.set_runtime("tts_enabled", True)
    for key, value in runtime.items():
        cfg.set_runtime(key, value)
    return cfg


async def _wait_idle(svc: EngineerService, timeout: float = 4.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if svc._current_task is None:  # noqa: SLF001
            await asyncio.sleep(0.005)
            return
        await asyncio.sleep(0.01)
    raise AssertionError("generation did not finish")


def _plans() -> list[dict[str, Any]]:
    return [
        {"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [19]},
        {"id": "B", "compounds": ["MEDIUM", "HARD"], "pit_laps": [26]},
    ]


def _saved_store(tmp_path: Path) -> StrategyStore:
    store = StrategyStore(tmp_path / "strategy")
    store.observe_live({"session_uid": "uid-test", "total_laps": 58, "track_id": 10})
    store.update_draft(58, _plans())
    store.save()
    assert store.snapshot()["saved"]["locked"] is True
    return store


def test_strategy_context_is_least_privilege_and_never_exposes_drafts(tmp_path: Path) -> None:
    store = _saved_store(tmp_path)
    svc = EngineerService(_cfg(tmp_path), RaceState(), audio=_Audio(), mock=True, strategy_store=store)
    # Driver reply: full locked plans allowed, with public-radio secrecy rules.
    reply_ctx = svc._strategy_context_block(kind="reply", user_text="Plan A 怎么安排？", trigger=None, control_feedback=None)  # noqa: SLF001
    assert reply_ctx is not None
    assert "Plan A（1 停）：SOFT 1-19圈 → 进站 → MEDIUM 20-58圈" in reply_ctx
    assert "Plan B（1 停）：MEDIUM 1-26圈 → 进站 → HARD 27-58圈" in reply_ctx
    assert "公共无线电保密规则" in reply_ctx and "绝不能附带" in reply_ctx and "set_plan" in reply_ctx
    # Ordinary unsolicited trigger gets no strategy details at all.
    assert svc._strategy_context_block(kind="proactive", user_text=None, trigger={"code": "TYRE"}, control_feedback=None) is None  # noqa: SLF001
    # Follow-up to a control action carries no full plan details.
    assert svc._strategy_context_block(kind="reply", user_text="switch", trigger=None, control_feedback="result") is None  # noqa: SLF001
    # Pit-lap turn is authorized for active plan only.
    pit_ctx = svc._strategy_context_block(kind="proactive", user_text=None, trigger={"code": "STRATEGY_PIT"}, control_feedback=None)  # noqa: SLF001
    assert pit_ctx is not None and "Plan A（1 停）" in pit_ctx and "Plan B（1 停）" not in pit_ctx
    # Control whitelist advertises set_plan only when a locked strategy exists.
    instructions = svc._control_instructions()  # noqa: SLF001
    assert "set_plan" in instructions and "Plan A、Plan B" in instructions and "当前激活 Plan A" in instructions
    # Draft (not locked) is never visible to the model.
    draft_store = StrategyStore(tmp_path / "draft_strategy")
    draft_store.observe_live({"session_uid": "uid-draft", "total_laps": 58})
    draft_store.update_draft(58, _plans())
    draft_svc = EngineerService(_cfg(tmp_path / "draft_env"), RaceState(), audio=_Audio(), mock=True, strategy_store=draft_store)
    assert draft_svc._strategy_context_block(kind="reply", user_text="Plan A 怎么安排？", trigger=None, control_feedback=None) is None  # noqa: SLF001
    assert "set_plan" not in draft_svc._control_instructions()  # noqa: SLF001


def test_set_plan_hidden_control_updates_only_active_and_followup_is_concise(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        store = _saved_store(tmp_path)
        cfg = _cfg(tmp_path)
        audio = _Audio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False, strategy_store=store)
        try:
            _ScriptedClient.replies = [
                ['[[GMCTL {"action":"set_plan","plan":"b"}]]'],
                ["好，现在切换到 Plan B。"],
            ]
            await svc.submit_text("切换到 plan B", source="text")
            for _ in range(500):
                await asyncio.sleep(0.005)
                if len(_ScriptedClient.calls) >= 2 and svc._current_task is None and any(
                    m.get("role") == "assistant" and not m.get("pending") for m in svc.messages
                ):
                    break
            assert len(_ScriptedClient.calls) == 2
            saved = store.snapshot()["saved"]
            assert saved["active_plan"] == "B" and saved["plans"] == _plans()
            first_msgs = _ScriptedClient.calls[0]
            first_text = "\n".join(str(m.get("content", "")) for m in first_msgs)
            assert "Plan A（1 停）" in first_text and "set_plan" in first_text
            followup_msgs = _ScriptedClient.calls[1]
            followup_text = "\n".join(str(m.get("content", "")) for m in followup_msgs)
            assert "真实执行结果：成功" in followup_text and "Plan B" in followup_text
            assert "只简短确认" in followup_text and "绝不附带" in followup_text
            assert "Plan A（1 停）" not in followup_text and "Plan B（1 停）" not in followup_text
            assistants = [m for m in svc.messages if m.get("role") == "assistant"]
            assert len(assistants) == 1 and assistants[0]["text"] == "好，现在切换到 Plan B。"
            assert all("GMCTL" not in m.get("text", "") for m in svc.messages)
            assert all("GMCTL" not in p for p in audio.spoken)
            # Unknown plan fails truthfully without changing active_plan.
            _ScriptedClient.calls = []
            _ScriptedClient.replies = [
                ['[[GMCTL {"action":"set_plan","plan":"D"}]]'],
                ["计划 D 不存在，所以没有切换。"],
            ]
            await svc.submit_text("切换到 plan D", source="text")
            for _ in range(500):
                await asyncio.sleep(0.005)
                if len(_ScriptedClient.calls) >= 2 and svc._current_task is None and len([m for m in svc.messages if m.get("role") == "assistant"]) >= 2:
                    break
            assert store.snapshot()["saved"]["active_plan"] == "B"
            assert "真实执行结果：失败" in "\n".join(str(m.get("content", "")) for m in _ScriptedClient.calls[1])
            assert "不存在" in "\n".join(str(m.get("content", "")) for m in _ScriptedClient.calls[1])
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_saved_strategy_local_chime_always_and_optional_ai_announcement_is_secret_safe(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        store = _saved_store(tmp_path)
        cfg = _cfg(tmp_path, strategy_announce_on_save=False)
        audio = _Audio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False, strategy_store=store)
        try:
            await svc.notify_strategy_saved(store.snapshot())
            assert audio.chimes == 1 and _ScriptedClient.calls == [] and audio.spoken == []
            # Opt-in: chime + one bounded AI confirmation, with no strategy details in the prompt.
            cfg.set_runtime("strategy_announce_on_save", True)
            _ScriptedClient.replies = [["比赛策略已保存并锁定。"]]
            await svc.notify_strategy_saved(store.snapshot())
            await _wait_idle(svc)
            assert audio.chimes == 2 and len(_ScriptedClient.calls) == 1
            prompt_text = "\n".join(str(m.get("content", "")) for m in _ScriptedClient.calls[0])
            assert "STRATEGY_SAVED" not in prompt_text  # trigger code itself isn't dumped raw
            assert "比赛策略已保存" in prompt_text
            assert "Plan A（1 停）" not in prompt_text and "SOFT 1-19圈" not in prompt_text and "Plan B（1 停）" not in prompt_text
            assistant = [m for m in svc.messages if m.get("role") == "assistant"][-1]
            assert assistant["text"] == "比赛策略已保存并锁定。" and assistant["kind"] == "proactive"
            # Paused AI: chime still sounds, API is not called, clear local notice explains skip.
            calls_before = len(_ScriptedClient.calls)
            cfg.set_runtime("ai_paused", True)
            await svc.notify_strategy_saved(store.snapshot())
            assert audio.chimes == 3 and len(_ScriptedClient.calls) == calls_before
            assert "未发送" in svc.messages[-1]["text"] and "暂停" in svc.messages[-1]["text"]
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_conflict_event_is_emitted_once_and_service_uses_local_notice_tts(tmp_path: Path) -> None:
    async def run() -> None:
        events: list[dict[str, Any]] = []
        saves: list[dict[str, Any]] = []
        store = _ObservedStrategyStore(root=tmp_path / "strategy", event_sink=events.append, on_saved=saves.append)
        store.observe_live(None)
        store.begin_manual(58)
        store.save()
        assert len(saves) == 1 and saves[0]["saved"]["locked"] is True
        store.observe_live({"session_uid": "live-race-1", "total_laps": 60, "track_id": 10})
        assert len(events) == 1 and events[0]["type"] == "conflict_started"
        conflict = events[0]["conflict"]
        assert conflict["saved_total_laps"] == 58 and conflict["live_total_laps"] == 60
        saved_before = store.snapshot()["saved"]
        assert saved_before["total_laps"] == 58 and saved_before["locked"] is True
        # Re-observing must not repeat conflict event or notify flag.
        store.observe_live({"session_uid": "live-race-1", "total_laps": 60, "track_id": 10})
        assert len(events) == 1
        assert len(saves) == 1

        cfg = _cfg(tmp_path, ai_paused=True)
        audio = _Audio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False, strategy_store=store)
        try:
            await svc.announce_strategy_conflict(conflict)
            assert len(audio.notices) == 1
            text = audio.notices[0]
            assert "58" in text and "60" in text and "重新设置新的策略" in text and "原本策略" in text
            assert any(m.get("role") == "system" and m.get("text") == text for m in svc.messages)
            assert cfg.get("ai_paused") is True
            assert store.snapshot()["saved"] == saved_before
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_pit_lap_trigger_fires_once_for_active_plan_and_follows_switches(tmp_path: Path) -> None:
    async def run() -> None:
        store = _saved_store(tmp_path)
        svc = EngineerService(_cfg(tmp_path), RaceState(), audio=_Audio(), mock=True, strategy_store=store)
        try:
            now = time.time()
            feed(svc.state, full_packets(lap=19), now)
            svc._maybe_emit_strategy_pit_trigger()  # noqa: SLF001
            pending = [t for t in svc._pending_triggers if t.get("code") == "STRATEGY_PIT"]  # noqa: SLF001
            assert len(pending) == 1 and pending[0]["data"] == {"plan": "A", "pit_lap": 19}
            assert pending[0]["priority"] == "critical"
            svc._maybe_emit_strategy_pit_trigger()  # noqa: SLF001
            assert len([t for t in svc._pending_triggers if t.get("code") == "STRATEGY_PIT"]) == 1  # noqa: SLF001
            ctx = svc._strategy_context_block(kind="proactive", user_text=None, trigger=pending[0], control_feedback=None)  # noqa: SLF001
            assert ctx is not None and "本圈进站" in ctx and "Plan A（1 停）" in ctx and "Plan B（1 停）" not in ctx
            # Non-boundary lap produces nothing; switch to B then B's boundary 26 triggers.
            svc._pending_triggers.clear()  # noqa: SLF001
            feed(svc.state, full_packets(lap=20), now + 1)
            svc._maybe_emit_strategy_pit_trigger()  # noqa: SLF001
            assert not any(t.get("code") == "STRATEGY_PIT" for t in svc._pending_triggers)  # noqa: SLF001
            store.set_active_plan("B")
            feed(svc.state, full_packets(lap=26), now + 2)
            svc._maybe_emit_strategy_pit_trigger()  # noqa: SLF001
            pending = [t for t in svc._pending_triggers if t.get("code") == "STRATEGY_PIT"]  # noqa: SLF001
            assert len(pending) == 1 and pending[0]["data"] == {"plan": "B", "pit_lap": 26}
            ctx_b = svc._strategy_context_block(kind="proactive", user_text=None, trigger=pending[0], control_feedback=None)  # noqa: SLF001
            assert ctx_b is not None and "Plan B（1 停）" in ctx_b and "Plan A（1 停）" not in ctx_b
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_server_strategy_callbacks_schedule_chime_and_conflict_tts_tasks(tmp_path: Path) -> None:
    async def run() -> None:
        srv = GridMindServer.__new__(GridMindServer)
        srv._tasks = []  # noqa: SLF001
        srv.config = _cfg(tmp_path, strategy_announce_on_save=False)
        audio = _Audio()
        srv.strategy_store = _ObservedStrategyStore(
            root=tmp_path / "strategy", event_sink=srv._on_strategy_event, on_saved=srv._on_strategy_saved,
        )
        srv.service = EngineerService(srv.config, RaceState(), audio=audio, mock=True, strategy_store=srv.strategy_store)
        try:
            store = srv.strategy_store
            store.observe_live(None)
            store.begin_manual(58)
            store.save()
            await asyncio.gather(*list(srv._tasks))  # noqa: SLF001
            assert audio.chimes == 1 and not audio.spoken and all(m.get("role") != "assistant" for m in srv.service.messages)
            store.observe_live({"session_uid": "live-next", "total_laps": 60, "track_id": 10})
            await asyncio.gather(*list(srv._tasks))  # noqa: SLF001
            assert len(audio.notices) == 1 and "58" in audio.notices[0] and "60" in audio.notices[0]
            assert any("重新设置新的策略" in m.get("text", "") for m in srv.service.messages)
        finally:
            await srv.service.shutdown()

    asyncio.run(run())
