from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from pitwall import service as service_mod
from pitwall.ai.context import build_messages, trigger_provenance
from pitwall.ai.control import CONTROL_PREFIX, ControlProtocolError, parse_control_text
from pitwall.config import Config, DEFAULTS
from pitwall.service import EngineerService, _continuation_prefix, _strip_proactive_ack
from pitwall.telemetry.state import RaceState


class _FakeAudio:
    def __init__(self) -> None:
        self.speaking = False
        self.listening = False
        self.spoken: list[str] = []
        self.cancelled = 0
        self.acks = 0

    def set_speech_token(self, token: int) -> None:
        pass

    def cancel_speech(self) -> None:
        self.cancelled += 1
        self.speaking = False
        self.listening = False

    def enqueue_ack(self) -> None:
        self.acks += 1

    def enqueue_speech(self, piece: str, generation: int) -> None:
        self.spoken.append(piece)
        self.speaking = True

    def status(self) -> dict[str, Any]:
        return {"speaking": self.speaking, "listening": self.listening, "level": 0.0}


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


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("llm_base_url", "https://api.deepseek.com")
    cfg.set_runtime("llm_model", "scripted-model")
    cfg.set_runtime("llm_api_key", "sk-test-control")
    cfg.set_runtime("dialogue_style", "default")
    cfg.set_runtime("tts_enabled", True)
    cfg.set_runtime("proactive_enabled", True)
    return cfg


async def _wait_idle(svc: EngineerService, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if svc._current_task is None:  # noqa: SLF001
            return
        await asyncio.sleep(0.005)
    raise AssertionError("generation did not finish")


def _sector_trigger(tid: str = "sector-1") -> dict[str, Any]:
    return {
        "id": tid, "t": time.time(), "code": "SECTOR", "label": "第二段 · 与当前最快对比",
        "detail": "第二赛段 35.999 秒，比当前最快慢 0.100 秒。", "detail_en": "Sector 2: 35.999 seconds. That is 0.100 slower than the current fastest.",
        "label_en": "Sector 2 - vs current fastest", "priority": "high", "tone": "info", "direct": True,
    }


def _q3_trigger(tid: str = "q3-1") -> dict[str, Any]:
    return {"id": tid, "t": time.time(), "code": "Q3RANK", "label": "Q3 全员当前排名", "detail": "Q3 当前排名：P1 Alpha，P2 Beta。", "priority": "high", "tone": "info", "direct": True}


def _drop_trigger(tid: str = "drop-1") -> dict[str, Any]:
    return {"id": tid, "t": time.time(), "code": "POSITION", "label": "排位名次下降 · P3→P5", "detail": "对手刷新成绩，你掉到 P5。", "priority": "high", "tone": "warn", "direct": True}


# ----------------------------------------------------------------- L1 provenance
def test_trigger_provenance_classifies_and_builds_internal_system_turn() -> None:
    assert trigger_provenance({"code": "COLL"})[0] == "track_visible"
    assert trigger_provenance({"code": "SCAR"})[0] == "track_visible"
    assert trigger_provenance({"code": "RDFL"})[0] == "track_visible"
    assert trigger_provenance({"code": "PENA", "data": {"event_code": "PENA"}})[0] == "race_control"
    assert trigger_provenance({"code": "FUEL"})[0] == "car_telemetry"
    assert trigger_provenance({"code": "SECTOR"})[0] == "session_timing"
    assert trigger_provenance({"label": "未知", "direct": True})[0] == "fixed_script"
    assert trigger_provenance({"code": "WHATEVER"})[0] == "system_event"

    snapshot = {"live": False}
    trigger = {"label": "红旗", "detail": "红旗出示，赛道中断。", "priority": "critical", "code": "RDFL"}
    msgs = build_messages(system_prompt="角色", snapshot=snapshot, gear="standard", history=[], trigger=trigger)
    last = msgs[-1]
    assert last["role"] == "system"
    assert "driver_spoke=false" in last["content"] and "来源=track_visible" in last["content"]
    assert "不是车手发言" in last["content"] and "Copy that" in last["content"] and "不要" in last["content"]
    assert "I saw that" in last["content"]
    # Genuine driver replies still use the user role unchanged.
    reply = build_messages(system_prompt="角色", snapshot=snapshot, gear="standard", history=[], user_text="现在进站吗？")
    assert reply[-1] == {"role": "user", "content": "现在进站吗？"}


def test_proactive_ack_opener_fallback_only_targets_system_turns() -> None:
    assert _strip_proactive_ack("Copy, mate. Yellow flag ahead.") == "Yellow flag ahead."
    assert _strip_proactive_ack("Copy that. Safety car is out.") == "Safety car is out."
    assert _strip_proactive_ack("Roger that, buddy — we can see debris.") == "We can see debris."
    assert _strip_proactive_ack("收到，前方黄旗，注意减速。") == "前方黄旗，注意减速。"
    assert _strip_proactive_ack("明白。赛道上有碎片。") == "赛道上有碎片。"
    assert _strip_proactive_ack("Yellow flag ahead. Lift.") == "Yellow flag ahead. Lift."
    assert _strip_proactive_ack("Copycat behaviour is not relevant.") == "Copycat behaviour is not relevant."


def test_model_proactive_reply_loses_ack_and_player_reply_keeps_copy(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
        try:
            _ScriptedClient.replies = [["Copy, mate. ", "Yellow flag ahead. Slow down."]]
            await svc._start_generation(kind="proactive", trigger={"id":"red-1","t":time.time(),"code":"RDFL","label":"红旗","detail":"红旗出示，赛道中断。","priority":"critical","tone":"danger"})  # noqa: SLF001
            await _wait_idle(svc)
            assistant = [m for m in svc.messages if m.get("role") == "assistant"]
            assert len(assistant) == 1 and assistant[0]["text"] == "Yellow flag ahead. Slow down."
            assert all("copy" not in piece.lower() for piece in audio.spoken)
            first_call = _ScriptedClient.calls[0]
            assert first_call[-1]["role"] == "system" and "driver_spoke=false" in first_call[-1]["content"]
            assert "来源=track_visible" in first_call[-1]["content"]

            # A genuine player reply may still acknowledge with Copy that.
            audio.speaking = False
            _ScriptedClient.calls = []
            _ScriptedClient.replies = [["Copy that. ", "Box this lap."]]
            await svc.submit_text("Should I box now?", source="voice")
            await _wait_idle(svc)
            reply = [m for m in svc.messages if m.get("role") == "assistant"][-1]
            assert reply["text"] == "Copy that. Box this lap."
            assert any(m.get("role") == "user" and m.get("content") == "Should I box now?" for m in _ScriptedClient.calls[-1])
            assert any("【隐藏控制协议" in str(m.get("content", "")) for m in _ScriptedClient.calls[-1])
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_builtin_prompt_has_provenance_rules_and_old_hash_migrates(tmp_path: Path) -> None:
    from pitwall.ai.prompt import DEFAULT_SYSTEM_PROMPT
    from pitwall.config import LEGACY_SYSTEM_PROMPT_HASHES

    assert "系统事件不是车手发言" in DEFAULT_SYSTEM_PROMPT
    assert "4458219680075a38bb206371ca48be12202ee16bf3f589918b2835af4c04e861" in LEGACY_SYSTEM_PROMPT_HASHES
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"system_prompt": "older built-in", "llm_api_key": "sk-keep"}), encoding="utf-8")
    # arbitrary custom prompt is preserved
    cfg = Config(legacy)
    assert cfg.get("system_prompt") == "older built-in" and cfg.get("llm_api_key") == "sk-keep"


# ----------------------------------------------------------------- L2 arbitration
def test_player_reply_preempts_and_continuation_connector_zh(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        try:
            await svc.submit_text("现在轮胎怎么样？", source="text")
            svc._record_triggers([_sector_trigger(), _q3_trigger()])  # noqa: SLF001
            assert len(svc._direct_pending) == 2  # noqa: SLF001
            await svc._deliver_direct_announcement()  # noqa: SLF001
            assert svc._active_direct_item is None  # noqa: SLF001 (held while reply is active)
            await _wait_idle(svc)
            reply = [m for m in svc.messages if m.get("role") == "assistant" and m.get("kind") == "reply"][-1]
            assert reply["pending"] is False and reply["text"]
            # Reply audio is still playing: callout must keep waiting.
            assert audio.speaking is True
            await svc._deliver_direct_announcement()  # noqa: SLF001
            assert svc._active_direct_item is None  # noqa: SLF001
            audio.speaking = False
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            direct1 = [m for m in svc.messages if m.get("role") == "assistant" and m.get("kind") == "proactive"][-1]
            assert direct1["text"] == "另外，第二赛段 35.999 秒，比当前最快慢 0.100 秒。"
            assert direct1["meta"]["direct"] is True
            audio.speaking = False
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            direct2 = [m for m in svc.messages if m.get("role") == "assistant" and m.get("kind") == "proactive"][-1]
            assert direct2["text"] == "Q3 当前排名：P1 Alpha，P2 Beta。"
            assert not direct2["text"].startswith("另外")
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_idle_script_gets_no_continuation_and_english_uses_also(tmp_path: Path) -> None:
    assert _continuation_prefix("zh") == "另外，"
    assert _continuation_prefix("en") == "Also, "

    async def run() -> None:
        cfg = _cfg(tmp_path)
        cfg.set_runtime("dialogue_style", "bono_mercedes_en")
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        try:
            # Idle callout: no recent driver reply, plain English text.
            svc._record_triggers([_sector_trigger("idle-1")])  # noqa: SLF001
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            msg = [m for m in svc.messages if m.get("role") == "assistant"][-1]
            assert msg["text"] == "Sector 2: 35.999 seconds. That is 0.100 slower than the current fastest."
            assert not msg["text"].startswith("Also")

            # After an English player reply, the first callout is connected naturally.
            audio.speaking = False
            await svc.submit_text("How are the tyres?", source="voice")
            svc._record_triggers([_sector_trigger("after-en")])  # noqa: SLF001
            await _wait_idle(svc)
            audio.speaking = False
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            msg2 = [m for m in svc.messages if m.get("role") == "assistant" and m.get("kind") == "proactive"][-1]
            assert msg2["text"].startswith("Also, Sector 2:")
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_direct_script_interrupted_by_ptt_is_requeued_and_connected_after_reply(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
        try:
            svc._record_triggers([_sector_trigger("interrupted")])  # noqa: SLF001
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            assert svc._active_direct_item is not None and audio.speaking is True  # noqa: SLF001
            await svc.on_ptt_down()
            assert svc._active_direct_item is None  # noqa: SLF001
            assert len(svc._direct_pending) == 1  # noqa: SLF001
            assert audio.speaking is False
            await svc.on_ptt_up()
            await svc.on_transcript("现在需要进站吗？")
            await _wait_idle(svc)
            # Reply must be delivered before callout; reply is completed and pending audio belongs to it.
            assert svc._reply_continuation_due is True  # noqa: SLF001
            audio.speaking = False
            await svc._deliver_direct_announcement()  # noqa: SLF001
            await _wait_idle(svc)
            direct = [m for m in svc.messages if m.get("role") == "assistant" and m.get("kind") == "proactive"][-1]
            assert direct["text"].startswith("另外，第二赛段")
            assert direct["text"].count("另外") == 1
        finally:
            await svc.shutdown()

    asyncio.run(run())


# ----------------------------------------------------------------- L3 switches/protocol
def test_control_parser_and_switch_defaults() -> None:
    for key in ("script_qualifying_sectors", "script_q3_order", "script_position_drop"):
        assert DEFAULTS[key] is True
    parsed = parse_control_text('[[GMCTL {"action":"set_script","script":"q3_order","enabled":false}]]')
    assert parsed["action"] == "set_script" and parsed["enabled"] is False
    with pytest.raises(ControlProtocolError):
        parse_control_text("好的，已经关闭 [[GMCTL {}]]")
    with pytest.raises(ControlProtocolError):
        parse_control_text("[[GMCTL not-json]]")
    with pytest.raises(ControlProtocolError):
        parse_control_text("[[GMCTL [] ]]")


def test_three_direct_scripts_switch_independently_and_disable_purges_queue(tmp_path: Path) -> None:
    async def run() -> None:
        cfg = _cfg(tmp_path)
        svc = EngineerService(cfg, RaceState(), audio=_FakeAudio(), mock=False)
        try:
            svc._record_triggers([_sector_trigger("s1"), _q3_trigger("q1"), _drop_trigger("d1")])  # noqa: SLF001
            assert [t["id"] for t in svc._direct_pending] == ["s1", "q1", "d1"]  # noqa: SLF001
            svc._direct_pending.clear()  # noqa: SLF001
            # Disable q3_order only.
            r = await svc._execute_control_raw('[[GMCTL {"action":"set_script","script":"q3_order","enabled":false}]]')  # noqa: SLF001
            assert r["ok"] is True and cfg.get("script_q3_order") is False
            assert cfg.get("script_qualifying_sectors") is True and cfg.get("script_position_drop") is True
            svc._record_triggers([_sector_trigger("s2"), _q3_trigger("q2"), _drop_trigger("d2")])  # noqa: SLF001
            assert [t["id"] for t in svc._direct_pending] == ["s2", "d2"]  # noqa: SLF001
            # Disable sector script: queue purge removes existing sector item only.
            r = await svc._execute_control_raw('[[GMCTL {"action":"set_script","script":"qualifying_sectors","enabled":false}]]')  # noqa: SLF001
            assert r["ok"] is True and [t["id"] for t in svc._direct_pending] == ["d2"]  # noqa: SLF001
            # Invalid key/type must fail without changing anything.
            before = cfg.as_dict()
            for raw in (
                '[[GMCTL {"action":"set_script","script":"weather","enabled":false}]]',
                '[[GMCTL {"action":"set_script","script":"position_drop","enabled":"false"}]]',
                '[[GMCTL {"action":"hack","script":"position_drop","enabled":false}]]',
                '[[GMCTL nope]]',
            ):
                bad = await svc._execute_control_raw(raw)  # noqa: SLF001
                assert bad["ok"] is False and "message" in bad
            assert cfg.as_dict() == before
            assert Config(tmp_path / "config.json").get("script_qualifying_sectors") is False
            assert Config(tmp_path / "config.json").get("script_q3_order") is False
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_hidden_control_success_feedback_cross_chunk_no_leak(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
        try:
            # Pending sector script should be removed when the switch is turned off.
            svc._record_triggers([_sector_trigger("persector")])  # noqa: SLF001
            raw = '[[GMCTL {"action":"set_script","script":"qualifying_sectors","enabled":false}]]'
            chunks = [raw[:1], raw[1:4], raw[4:9], raw[9:41], raw[41:73], raw[73:]]
            assert "".join(chunks) == raw
            _ScriptedClient.replies = [chunks, ["好", "的，", "已经帮你关闭", "赛段对比播报了。"]]
            await svc.submit_text("以后别播报赛段时间了", source="text")
            for _ in range(400):
                await asyncio.sleep(0.005)
                assistants = [m for m in svc.messages if m.get("role") == "assistant" and not m.get("pending")]
                if len(_ScriptedClient.calls) >= 2 and svc._current_task is None and assistants:
                    break
            assert len(_ScriptedClient.calls) == 2
            assert cfg.get("script_qualifying_sectors") is False
            assert len(svc._direct_pending) == 0  # noqa: SLF001
            assistants = [m for m in svc.messages if m.get("role") == "assistant"]
            assert len(assistants) == 1 and "关闭" in assistants[0]["text"] and "赛段" in assistants[0]["text"]
            assert all("GMCTL" not in m["text"] for m in svc.messages)
            assert all("GMCTL" not in piece for piece in audio.spoken)
            first_msgs = _ScriptedClient.calls[0]
            protocol_notes = [m["content"] for m in first_msgs if str(m.get("content", "")).startswith("【隐藏控制协议 · 内部说明")]
            assert protocol_notes and "qualifying_sectors" in protocol_notes[0]
            followup_msgs = _ScriptedClient.calls[1]
            feedback_notes = [m["content"] for m in followup_msgs if "真实执行结果：" in str(m.get("content", ""))]
            assert feedback_notes and "成功" in feedback_notes[0] and "关闭" in feedback_notes[0]
            assert all(not str(m.get("content", "")).startswith("【隐藏控制协议 · 内部说明") for m in followup_msgs)
            # Conversation history only keeps one user question and one final answer.
            assert sum(1 for m in svc.messages if m.get("role") == "user") == 1
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_hidden_control_failure_is_reported_to_model_and_state_unchanged(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
        try:
            _ScriptedClient.replies = [
                ['[[GMCTL {"action":"set_script","script":"not_a_script","enabled":false}]]'],
                ["这个开关", "没有改成，仍然保持原样。"],
            ]
            await svc.submit_text("把那个不存在的播报关掉", source="text")
            for _ in range(400):
                await asyncio.sleep(0.005)
                assistants = [m for m in svc.messages if m.get("role") == "assistant" and not m.get("pending")]
                if len(_ScriptedClient.calls) >= 2 and svc._current_task is None and assistants:
                    break
            assert len(_ScriptedClient.calls) == 2
            assert cfg.get("script_qualifying_sectors") is True
            assert cfg.get("script_q3_order") is True and cfg.get("script_position_drop") is True
            feedback = "\n".join(str(m.get("content", "")) for m in _ScriptedClient.calls[1] if "真实执行结果：" in str(m.get("content", "")))
            assert "真实执行结果：失败" in feedback and "未知的自动播报开关" in feedback
            final = [m for m in svc.messages if m.get("role") == "assistant"][-1]
            assert final["text"] == "这个开关没有改成，仍然保持原样。"
            assert all("GMCTL" not in m.get("text", "") for m in svc.messages)
            assert all("GMCTL" not in p for p in audio.spoken)
        finally:
            await svc.shutdown()

    asyncio.run(run())


def test_inline_control_marker_in_followup_is_neither_executed_nor_leaked(tmp_path: Path, monkeypatch) -> None:
    _ScriptedClient.calls = []
    monkeypatch.setattr(service_mod, "OpenAICompatClient", _ScriptedClient)

    async def run() -> None:
        cfg = _cfg(tmp_path)
        audio = _FakeAudio()
        svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
        try:
            _ScriptedClient.replies = [
                ['[[GMCTL {"action":"set_script","script":"q3_order","enabled":false}]]'],
                ['好的，[[GMCTL {"action":"set_script","script":"position_drop","enabled":false}]]'],
            ]
            await svc.submit_text("关掉 Q3 排名播报", source="text")
            for _ in range(400):
                await asyncio.sleep(0.005)
                assistants = [m for m in svc.messages if m.get("role") == "assistant" and not m.get("pending")]
                if len(_ScriptedClient.calls) >= 2 and svc._current_task is None and assistants:
                    break
            assert len(_ScriptedClient.calls) == 2
            assert cfg.get("script_q3_order") is False and cfg.get("script_position_drop") is True
            # Second directive was rejected; raw marker never shown or spoken.
            assert all("GMCTL" not in m.get("text", "") for m in svc.messages)
            assert all("GMCTL" not in p for p in audio.spoken)
            assert any(m.get("text") == "好的，" for m in svc.messages if m.get("role") == "assistant")
        finally:
            await svc.shutdown()

    asyncio.run(run())
