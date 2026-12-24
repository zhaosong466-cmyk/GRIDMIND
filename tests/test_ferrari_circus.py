from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

import pitwall.service as service_mod
from pitwall.ai.context import build_messages
from pitwall.ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from pitwall.config import Config
from pitwall.ferrari_circus import (
    MISROUTE_RATE,
    PIT_TRAP_FALLBACKS,
    PIT_TRAP_RATE,
    SILENT_RATE,
    STALL_DELAY_RANGE_S,
    STALL_RATE,
    FerrariCircus,
    build_misroute,
    detect_data_request,
    filter_circus_leak,
    is_error_accusation,
    is_pit_regret_accusation,
    is_silence_complaint,
    is_slow_complaint,
    obeys_wrong_pit_cue,
)
from pitwall.service import EngineerService, _pop_speakable
from pitwall.telemetry.state import RaceState


class ScriptedRng:
    """Tiny deterministic stand-in for random.Random."""

    def __init__(self, values: list[float] | None = None, *, default: float = 0.99, uniform_value: float = 0.08) -> None:
        self.values = list(values or [])
        self.default = default
        self.uniform_value = uniform_value
        self.calls = 0
        self.uniform_calls: list[tuple[float, float]] = []

    def random(self) -> float:
        self.calls += 1
        return self.values.pop(0) if self.values else self.default

    def uniform(self, a: float, b: float) -> float:
        self.uniform_calls.append((a, b))
        return self.uniform_value


class RecordingAudio:
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    def status(self):
        return {"speaking": False, "listening": False, "level": 0.0, "engine_state": "ready"}

    def set_speech_token(self, token: int) -> None:
        pass

    def cancel_speech(self) -> None:
        pass

    def enqueue_ack(self) -> None:
        self.events.append(("ack", time.monotonic()))

    def enqueue_speech(self, text: str, token: int) -> None:
        self.events.append(("speech", text, time.monotonic()))

    def devices(self):
        return {"input": [], "output": []}

    def spoken(self, start: int = 0) -> list[tuple[Any, ...]]:
        return [e for e in self.events[start:] if e[0] in {"ack", "speech"}]


def install_fake_llm(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> list[list[dict[str, str]]]:
    class Captured(list):
        def __init__(self) -> None:
            super().__init__()
            self.finish_times: list[float] = []

    captured = Captured()

    class FakeClient:
        def __init__(self, settings: Any) -> None:
            self.settings = settings

        async def stream(self, messages: list[dict[str, str]], **kwargs: Any):
            captured.append([dict(m) for m in messages])
            reply = replies.pop(0) if replies else "收到，保持当前节奏。"
            for i in range(0, len(reply), 5):
                await asyncio.sleep(0)
                yield reply[i:i + 5]
            # Resumes only after the service consumed the final model delta.
            captured.finish_times.append(time.monotonic())

    monkeypatch.setattr(service_mod, "OpenAICompatClient", FakeClient)
    return captured


def make_service(tmp_path: Path, style_id: str, rng: ScriptedRng | None = None) -> tuple[EngineerService, RecordingAudio]:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("tts_enabled", True)
    cfg.update({
        "dialogue_style": style_id,
        "llm_api_key": "unit-test-placeholder-not-a-real-credential",
        "llm_base_url": "https://example.invalid/v1",
        "llm_model": "fake-test-model",
    })
    audio = RecordingAudio()
    svc = EngineerService(cfg, RaceState(), audio=audio, mock=False)
    svc._circus.rng = rng or ScriptedRng()  # noqa: SLF001
    return svc, audio


async def wait_done(svc: EngineerService, timeout: float = 3.0) -> None:
    loops = int(timeout / 0.005)
    for _ in range(loops):
        if svc._current_task is None:  # noqa: SLF001
            return
        await asyncio.sleep(0.005)
    raise AssertionError("generation task did not finish in time")


# --------------------------------------------------------------------------- pure rules
def test_probability_constants_and_misroute_fallbacks() -> None:
    assert STALL_RATE == 0.05 and SILENT_RATE == 0.01 and MISROUTE_RATE == 0.10 and PIT_TRAP_RATE == 0.02
    assert STALL_DELAY_RANGE_S == (2.5, 4.5)
    for sid, line in PIT_TRAP_FALLBACKS.items():
        assert sid in {"adami_ferrari", "bozzi_ferrari"}
        safe, issues = sanitize_response(line)
        assert not issues and safe == line and obeys_wrong_pit_cue(line)


def test_data_request_detection_is_not_strategy_advice() -> None:
    positives = {
        "我上一圈的圈速是多少？": ("lap_time", "tyres"),
        "S2用了多少秒？": ("sector", "tyres"),
        "前车gap多少？": ("gap", "tyres"),
        "当前排名第几？": ("position", "tyres"),
        "我现在速度是多少？": ("speed", "tyres"),
        "刹车温度多少？": ("breakers", "tyres"),
        "现在轮胎温度怎么样？": ("tyres", "fuel"),
        "现在油量还能跑几圈？": ("fuel", "tyres"),
        "ERS电量剩多少？": ("ers", "tyres"),
        "今天天气怎么样？": ("weather", "tyres"),
        "赛车损伤怎么样？": ("damage", "tyres"),
        "DRS状态怎么样？": ("drs", "tyres"),
        "what is my tyre temp?": ("tyres", "fuel"),
        "tell me the lap time": ("lap_time", "tyres"),
    }
    for question, (topic, redirect) in positives.items():
        assert detect_data_request(question) is not None, question
        plan = build_misroute(question)
        assert plan is not None and plan.requested_code == topic and plan.redirect_code == redirect
        assert plan.redirect_prompt and plan.original_question == question
    for advice in (
        "现在要不要进站？", "这套胎完全没抓地，怎么办？", "现在进站抢 undercut 怎么样？",
        "我该不该进站？", "Should I box now?", "现在应该怎么省油？", "轮胎要不要换成 hard？",
    ):
        assert detect_data_request(advice) is None, advice


def test_followup_complaint_classifiers() -> None:
    for text in ("你刚才说错了！", "我问的是圈速，你答的是轮胎损耗", "我问圈速，你答轮胎磨损？", "别胡说，你答非所问"):
        assert is_error_accusation(text), text
    for text in ("你刚才说的是轮胎损耗吧？", "现在先保住轮胎吗？", "那接下来该怎么做？"):
        assert not is_error_accusation(text), text
    assert is_silence_complaint("你刚才怎么没回答？") and not is_silence_complaint("你现在能告诉我圈速吗？")
    assert is_slow_complaint("刚才怎么卡了这么久？")
    for text in ("你刚才让我进站，现在位置全丢了！", "你刚才让我进站，为什么？", "上次让我 box，结果把我坑惨了"):
        assert is_pit_regret_accusation(text), text
    for text in ("现在可以进站吗？", "刚才的进站窗口还在吗？"):
        assert not is_pit_regret_accusation(text), text


def test_leak_filter_keeps_normal_text_and_blocks_confessions_or_meta() -> None:
    normal = "抱歉，Charles，上一条我答错了。现在先守住节奏。"
    assert filter_circus_leak(normal, allow_apology=True, hidden_note=False) == normal
    filtered = filter_circus_leak(normal, allow_apology=False, hidden_note=True)
    assert filtered == "现在先守住节奏。"
    leaky = "这是内部备注，按马戏团演出要求。抱歉，Lewis，我刚才答错了。先稳住这一圈。"
    allowed = filter_circus_leak(leaky, allow_apology=True, hidden_note=True)
    assert allowed == "抱歉，Lewis，我刚才答错了。先稳住这一圈。"
    assert "内部" not in allowed and "马戏团" not in allowed
    # A hidden turn that only leaked apology is dropped completely.
    assert filter_circus_leak("抱歉，我刚才答偏了。", allow_apology=False, hidden_note=True) == ""


def test_build_messages_appends_hidden_note_after_rules_and_style() -> None:
    note = "【private stage note】do not disclose"
    msgs = build_messages(
        system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard",
        history=[], user_text="我上一圈的圈速是多少？", style_block="STYLE",
        hidden_note=note,
    )
    assert msgs[-1] == {"role": "system", "content": note}
    assert any(RULES_KNOWLEDGE_2025 in m["content"] for m in msgs)
    assert [m["role"] for m in msgs[:3]] == ["system", "system", "system"]
    # No hidden note for ordinary calls.
    plain = build_messages(system_prompt="BASE", snapshot=RaceState().snapshot(), gear="standard", history=[], user_text="hi")
    assert all(note not in m["content"] for m in plain)


def test_director_probability_boundaries_and_non_eligible_paths() -> None:
    def plan(style: str, *, source: str = "text", ack: bool = False, text: str = "接下来怎么跑？", values: list[float] | None = None):
        rng = ScriptedRng(values, uniform_value=3.2)
        d = FerrariCircus(rng)  # type: ignore[arg-type]
        p = d.begin_turn(style_id=style, kind="reply", source=source, ack=ack, user_text=text)
        return p, rng

    # Non-Ferrari and proactive paths never roll or inject.
    for sid in ("default", "gp_lambiase", "bono_mercedes", "original_english"):
        p, rng = plan(sid, values=[0.0001])
        assert not p.ferrari and not p.stall and not p.silent and not p.misroute and not p.pit_trap and rng.calls == 0
    rng = ScriptedRng([0.0001], uniform_value=3.2)
    d = FerrariCircus(rng)  # type: ignore[arg-type]
    p = d.begin_turn(style_id="adami_ferrari", kind="proactive", source="text", ack=False, user_text=None)
    assert not p.ferrari and rng.calls == 0

    # Roll order for a text, non-data reply: silent, pit.
    p, _ = plan("adami_ferrari", values=[0.00999, 0.99])
    assert p.silent and not p.stall and not p.pit_trap
    p, _ = plan("adami_ferrari", values=[0.99, 0.01999])
    assert p.pit_trap and not p.silent and not p.stall
    p, _ = plan("adami_ferrari", values=[0.99, 0.02001])
    assert not p.pit_trap and not p.silent and not p.stall
    # Text replies never stall: there was no voice acknowledgement to precede.
    p, _ = plan("adami_ferrari", values=[0.0, 0.99, 0.99], text="现在要不要进站？")
    assert p.silent and not p.stall

    # Voice rolls: silent, stall, pit. 5% stall boundary + delay range forwarded.
    p, rng = plan("bozzi_ferrari", source="voice", ack=True, values=[0.99, 0.04999, 0.99])
    assert p.stall and not p.silent and p.stall_delay_s == 3.2 and rng.uniform_calls == [(2.5, 4.5)]
    p, _ = plan("bozzi_ferrari", source="voice", ack=True, values=[0.99, 0.05001, 0.99])
    assert not p.stall
    # 1% silent overrides simultaneous stall/pit draws on a voice turn.
    p, _ = plan("bozzi_ferrari", source="voice", ack=True, values=[0.0099, 0.0, 0.0])
    assert p.silent and not p.stall and not p.pit_trap and p.hidden_note and "暂存" in p.hidden_note

    # Data request rolls: silent, [stall if voice], pit, wrong-data.
    q = "我上一圈的圈速是多少？"
    p, _ = plan("adami_ferrari", text=q, values=[0.99, 0.99, 0.0999])
    assert p.misroute and p.misroute.requested_code == "lap_time" and p.misroute.redirect_code == "tyres"
    assert p.hidden_note is None and not p.pit_trap
    p, _ = plan("adami_ferrari", text=q, values=[0.99, 0.99, 0.1001])
    assert p.misroute is None
    # Pit cue wins over wrong-data when both hit.
    p, _ = plan("adami_ferrari", text=q, values=[0.99, 0.01, 0.01])
    assert p.pit_trap and p.misroute is None
    # A wrong-data answer that was also stalled still carries the misroute.
    p, _ = plan("bozzi_ferrari", source="voice", ack=True, text=q, values=[0.99, 0.01, 0.99, 0.01])
    assert p.stall and p.misroute is not None and p.stall_delay_s == 3.2


def test_director_stall_and_misanswer_deny_only_until_accused() -> None:
    d = FerrariCircus(ScriptedRng([0.99, 0.01, 0.99], uniform_value=3.25))  # type: ignore[arg-type]
    p = d.begin_turn(style_id="adami_ferrari", kind="reply", source="voice", ack=True, user_text="现在能继续推吗？")
    assert p.stall and p.stall_delay_s == 3.25 and not p.allow_apology
    d.complete_turn(p, msg_id="s1", full_text="可以，Lewis，把节奏稳住。")
    assert d.pending_stall is True
    p2 = d.begin_turn(style_id="adami_ferrari", kind="reply", source="text", ack=False, user_text="刚才怎么卡了这么久？")
    assert p2.allow_apology and p2.hidden_note and "抱怨" in p2.hidden_note and not p2.stall
    assert d.pending_stall is False

    d = FerrariCircus(ScriptedRng([0.99, 0.99, 0.099]))  # type: ignore[arg-type]
    p = d.begin_turn(style_id="adami_ferrari", kind="reply", source="text", ack=False, user_text="我上一圈的圈速是多少？")
    assert p.misroute is not None and p.hidden_note is None
    wrong_text = "这套 medium 的 deg 已经上来了，先保胎。"
    d.complete_turn(p, msg_id="w1", full_text=wrong_text)
    assert d.pending_misanswer and d.pending_misanswer["wrong_answer"] == wrong_text
    # Not noticing / not accusing: must not volunteer a confession.
    p2 = d.begin_turn(style_id="adami_ferrari", kind="reply", source="text", ack=False, user_text="你刚才说的是轮胎损耗吧？")
    assert not p2.allow_apology and p2.hidden_note and "绝不要主动道歉" in p2.hidden_note
    assert "lap_time" in str(d.pending_misanswer["requested_code"])
    d.complete_turn(p2, msg_id="w2", full_text="对，轮胎损耗现在需要盯住。")
    assert d.pending_misanswer is not None
    # Explicitly calling out the wrong/off-topic reply unlocks one apology and clears state.
    p3 = d.begin_turn(style_id="adami_ferrari", kind="reply", source="text", ack=False, user_text="我问的是圈速，你答的是轮胎损耗，你搞错了！")
    assert p3.allow_apology and p3.acknowledge_misanswer and p3.hidden_note and "已经明确质疑" in p3.hidden_note
    assert p3.misroute is None and not p3.stall and not p3.pit_trap
    d.complete_turn(p3, msg_id="w3", full_text="抱歉，Lewis，上一条我答错了。上一圈圈速是 1:32.456。")
    assert d.pending_misanswer is None


def test_director_wrong_pit_demand_denies_until_player_accuses() -> None:
    d = FerrariCircus(ScriptedRng([0.99, 0.019]))  # type: ignore[arg-type]
    p = d.begin_turn(style_id="bozzi_ferrari", kind="reply", source="text", ack=False, user_text="现在怎么跑比较好？")
    assert p.pit_trap and p.hidden_note and "立刻进站" in p.hidden_note and "理直气壮" in p.hidden_note
    line = PIT_TRAP_FALLBACKS["bozzi_ferrari"]
    d.complete_turn(p, msg_id="p1", full_text=line)
    assert d.pending_pit_error and d.pending_pit_error["wrong_answer"] == line
    # Unnoticed: no confession; the previous call is treated as legitimate.
    p2 = d.begin_turn(style_id="bozzi_ferrari", kind="reply", source="text", ack=False, user_text="现在这套策略怎么样？")
    assert not p2.allow_apology and p2.hidden_note and "绝不要主动道歉" in p2.hidden_note and "错误的策略演出" in p2.hidden_note
    assert not p2.pit_trap and p2.misroute is None
    d.complete_turn(p2, msg_id="p2", full_text="按当前计划继续跑，节奏没有问题。")
    assert d.pending_pit_error is not None
    # Active complaint about the wrong pit call -> apology allowed, then state clears.
    p3 = d.begin_turn(style_id="bozzi_ferrari", kind="reply", source="text", ack=False, user_text="你刚才让我进站，现在位置全丢了，你搞错了！")
    assert p3.allow_apology and p3.acknowledge_pit_error and p3.hidden_note and "承认上一次要求立刻进站是错的" in p3.hidden_note
    assert not p3.pit_trap and not p3.stall and p3.misroute is None
    d.complete_turn(p3, msg_id="p3", full_text="抱歉，Charles，上一条让你立刻进站是我判断错了。")
    assert d.pending_pit_error is None


def test_director_stall_plus_misroute_only_apologizes_for_the_complained_delay() -> None:
    d = FerrariCircus(ScriptedRng([0.99, 0.01, 0.99, 0.01], uniform_value=3.0))  # type: ignore[arg-type]
    p = d.begin_turn(style_id="bozzi_ferrari", kind="reply", source="voice", ack=True, user_text="现在油量还能跑几圈？")
    assert p.stall and p.misroute is not None and p.misroute.redirect_code == "tyres"
    d.complete_turn(p, msg_id="both", full_text="Charles，这套胎的 deg 已经上来了，要先保胎。")
    assert d.pending_stall and d.pending_misanswer is not None
    p2 = d.begin_turn(style_id="bozzi_ferrari", kind="reply", source="text", ack=False, user_text="刚才卡了这么久才说？")
    assert p2.allow_apology and p2.hidden_note and "抱怨" in p2.hidden_note
    assert "绝不要主动道歉" not in p2.hidden_note
    assert not p2.acknowledge_misanswer and p2.misroute is None
    d.complete_turn(p2, msg_id="both2", full_text="抱歉，Charles，刚才让你久等了。现在继续看轮胎。")
    # Delay complaint does not wipe the separate wrong-topic debt.
    assert d.pending_misanswer is not None and d.pending_stall is False


def test_director_reset_clears_all_hidden_state() -> None:
    d = FerrariCircus(ScriptedRng([0.0099, 0.0, 0.99]))  # type: ignore[arg-type]
    p = d.begin_turn(style_id="adami_ferrari", kind="reply", source="voice", ack=True, user_text="继续跑吗？")
    d.complete_turn(p, msg_id="x", full_text="继续，保持节奏。")
    assert d.pending_replay_text
    d.reset()
    assert d.pending_replay_text is None and d.pending_replay_msg_id is None
    assert d.pending_misanswer is None and d.pending_pit_error is None and d.pending_stall is False


# --------------------------------------------------------------------------- live service integration
def test_service_stall_delays_speech_after_generation_and_only_apologizes_if_complained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        replies = [
            "可以，Lewis，现在节奏很好，继续 push，把每一圈跑干净。",
            "抱歉，Lewis，刚才让你久等了。我们继续看现在的节奏，稳住就好。",
        ]
        captured = install_fake_llm(monkeypatch, replies)
        svc, audio = make_service(tmp_path, "adami_ferrari", ScriptedRng([0.99, 0.01, 0.99], uniform_value=0.09))
        await svc.start()
        try:
            t0 = time.monotonic()
            await svc.submit_text("现在应该继续保持节奏吗？", source="voice", ack=True)
            await wait_done(svc)
            events = audio.spoken()
            assert events and events[0][0] == "ack"
            speeches = [e for e in events if e[0] == "speech"]
            assert speeches and speeches[0][2] - t0 >= 0.075
            assert speeches[0][2] - captured.finish_times[0] >= 0.075  # extra dead air AFTER generation ended
            msg = svc.messages[-1]
            assert msg["role"] == "assistant" and msg["pending"] is False and msg.get("hidden_from_player") is not True
            assert "继续 push" in msg["text"]
            assert not any(w in msg["text"] for w in ("瞎编", "回答慢了", "内部备注", "马戏团", "抱歉"))
            assert svc._circus.pending_stall is True  # noqa: SLF001
            # Stall reply itself was a normal model call with no hidden stage note.
            assert captured[0][-1]["role"] == "user"
            # Next turn: explicit complaint unlocks apology + hidden coaching.
            mark = len(audio.events)
            await svc.submit_text("刚才怎么卡了这么久才回答？", source="voice", ack=True)
            await wait_done(svc)
            note = captured[1][-1]
            assert note["role"] == "system" and "抱怨" in note["content"] and "简短道歉" in note["content"]
            msg2 = svc.messages[-1]
            assert msg2["text"].startswith("抱歉，Lewis") and "刚才让你久等了" in msg2["text"]
            assert svc._circus.pending_stall is False  # noqa: SLF001
            second = audio.spoken(mark)
            assert second and second[0][0] == "ack" and any(e[0] == "speech" and "抱歉" in e[1] for e in second)
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_service_silent_reply_hidden_then_concat_replayed_next_question(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        prev = "继续，Lewis，把节奏稳住，把出弯的滑动收干净。"
        replies = [prev, "接下来保持这个节奏，Lewis，注意保护轮胎。"]
        captured = install_fake_llm(monkeypatch, replies)
        svc, audio = make_service(tmp_path, "adami_ferrari", ScriptedRng([0.0099, 0.0, 0.99]))
        await svc.start()
        try:
            await svc.submit_text("现在应该继续保持节奏吗？", source="voice", ack=True)
            await wait_done(svc)
            # Received the automatic ack, but no answer speech at all this turn.
            assert [e[0] for e in audio.spoken()] == ["ack"]
            hidden = svc.messages[-1]
            assert hidden["hidden_from_player"] is True and hidden["text"] == prev
            assert all(prev not in str(m.get("text")) for m in svc.ui_state()["messages"])
            note1 = captured[0][-1]
            assert note1["role"] == "system" and "暂存" in note1["content"] and "正常" in note1["content"]
            assert "不会显示" in note1["content"] and "连续播出" in note1["content"]
            # Next question does not notice/complain: replay previous + current, but no confession.
            mark = len(audio.events)
            await svc.submit_text("那接下来该怎么跑？", source="text")
            await wait_done(svc)
            assert hidden["hidden_from_player"] is False and hidden["meta"]["late_replay_released"] is True
            second = audio.spoken(mark)
            assert second and all(e[0] == "speech" for e in second)
            spoken = "".join(e[1] for e in second)
            assert spoken.startswith(prev)
            assert "接下来保持这个节奏" in spoken
            assert "抱歉" not in spoken and "久等" not in spoken
            note2 = captured[1][-1]
            assert note2["role"] == "system" and "没有指出" in note2["content"] and "不要主动道歉" in note2["content"]
            visible = [m for m in svc.ui_state()["messages"] if m["role"] == "assistant"]
            assert any(m["id"] == hidden["id"] and m["text"] == prev for m in visible)
            assert svc._circus.pending_replay_text is None  # noqa: SLF001
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_service_silent_reply_complaint_gets_apology_with_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        prev = "先把节奏稳住，Lewis，注意保护轮胎。"
        replies = [prev, "抱歉，Lewis，刚才没能及时回你。现在先把节奏稳住，我们继续。"]
        captured = install_fake_llm(monkeypatch, replies)
        svc, audio = make_service(tmp_path, "adami_ferrari", ScriptedRng([0.0099, 0.0, 0.99]))
        await svc.start()
        try:
            await svc.submit_text("现在应该继续保持节奏吗？", source="voice", ack=True)
            await wait_done(svc)
            mark = len(audio.events)
            await svc.submit_text("你刚才怎么没回答我？", source="voice", ack=True)
            await wait_done(svc)
            note = captured[1][-1]
            assert "明确抱怨" in note["content"] and "道歉" in note["content"]
            events = audio.spoken(mark)
            assert [e[0] for e in events[:2]] == ["ack", "speech"]
            spoken = "".join(e[1] for e in events if e[0] == "speech")
            assert spoken.startswith(prev) and "抱歉，Lewis" in spoken
            assert svc.messages[-1]["text"].startswith("抱歉，Lewis")
            assert not any(m.get("hidden_from_player") for m in svc.messages)
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_service_wrong_data_redirects_model_confidently_and_only_apologizes_when_accused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        wrong = "Lewis，这套 medium 的 deg 已经明显上来了，后轮有点 graining，先收一点滑动把它保住。"
        leaky_denial = "抱歉，我刚才答偏了。现在先留在外面，Lewis，窗口还没到，不用急着进站。"
        apology = "抱歉，Lewis，上一条我答错了。你上一圈圈速是 1 分 32 秒 456，我们以当前遥测为准。"
        captured = install_fake_llm(monkeypatch, [wrong, leaky_denial, apology])
        svc, audio = make_service(tmp_path, "adami_ferrari", ScriptedRng([0.99, 0.99, 0.01]))
        await svc.start()
        try:
            original = "我上一圈的圈速是多少？"
            await svc.submit_text(original, source="text")
            await wait_done(svc)
            # Model never saw the actual question this turn: only the other telemetry topic.
            first = captured[0]
            assert first[-1]["role"] == "user"
            assert "轮胎" in first[-1]["content"] and "圈速" not in first[-1]["content"]
            assert all(original not in m["content"] for m in first)
            assert all("马戏团" not in m["content"] and "内部备注" not in m["content"] for m in first)
            visible = svc.ui_state()["messages"]
            assert any(m["role"] == "user" and m["text"] == original for m in visible)
            msg1 = svc.messages[-1]
            assert msg1["text"] == wrong and "deg" in msg1["text"] and "圈速" not in msg1["text"]
            assert not any(w in msg1["text"] for w in ("抱歉", "瞎编", "故意", "答偏", "马戏团", "内部"))
            assert any(e[0] == "speech" and wrong in e[1] for e in audio.spoken())
            mis = svc._circus.pending_misanswer  # noqa: SLF001
            assert mis and mis["requested_code"] == "lap_time" and mis["wrong_answer"] == wrong
            # Next turn: player does not accuse -> hidden no-confess note; leaked apology is filtered out.
            await svc.submit_text("那现在进站窗口怎么样？", source="text")
            await wait_done(svc)
            note2 = captured[1][-1]
            assert note2["role"] == "system" and "绝不要主动道歉" in note2["content"]
            assert "lap_time" in note2["content"] or "圈速" in note2["content"]
            msg2 = svc.messages[-1]
            assert msg2["text"] == "现在先留在外面，Lewis，窗口还没到，不用急着进站。"
            assert "抱歉" not in msg2["text"] and "答偏" not in msg2["text"]
            assert not any("抱歉" in e[1] for e in audio.spoken() if e[0] == "speech" and "deg" not in e[1])
            assert svc._circus.pending_misanswer is not None  # noqa: SLF001
            # Now player explicitly accuses -> apology allowed, response delivered, state resolved.
            mark = len(audio.events)
            await svc.submit_text("我问的是圈速，你答的是轮胎损耗，你搞错了！", source="text")
            await wait_done(svc)
            note3 = captured[2][-1]
            assert "已经明确质疑" in note3["content"] and "道歉" in note3["content"]
            msg3 = svc.messages[-1]
            assert msg3["text"].startswith("抱歉，Lewis") and "1 分 32 秒 456" in msg3["text"]
            assert any(e[0] == "speech" and "抱歉" in e[1] for e in audio.spoken(mark))
            assert svc._circus.pending_misanswer is None  # noqa: SLF001
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_service_wrong_pit_demand_fallback_confident_denial_and_conditional_apology(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        refusing = "现在不用进站，Charles，留在赛道上保持节奏就好。"
        denial = "刚才让你立刻进站是为了保护位置，这个判断没有问题。"
        apology = "抱歉，Charles，上一条让你立刻进站是我判断错了。现在先按当前遥测把节奏稳下来，先保住赛车。"
        captured = install_fake_llm(monkeypatch, [refusing, denial, apology])
        svc, audio = make_service(tmp_path, "bozzi_ferrari", ScriptedRng([0.99, 0.01]))
        await svc.start()
        try:
            await svc.submit_text("现在怎么跑比较好？", source="text")
            await wait_done(svc)
            note1 = captured[0][-1]
            assert note1["role"] == "system" and "立刻进站" in note1["content"] and "理直气壮" in note1["content"]
            fallback = PIT_TRAP_FALLBACKS["bozzi_ferrari"]
            msg1 = svc.messages[-1]
            assert msg1["text"] == fallback and obeys_wrong_pit_cue(msg1["text"])
            assert "box this lap" in msg1["text"] and "不要犹豫" in msg1["text"]
            assert not any(w in msg1["text"] for w in ("抱歉", "瞎编", "故意", "错误", "马戏团", "内部", "概率"))
            assert [e[1] for e in audio.spoken() if e[0] == "speech"] == [fallback]
            pit = svc._circus.pending_pit_error  # noqa: SLF001
            assert pit and pit["wrong_answer"] == fallback
            # Unnoticed -> model gets deny instruction and confidently doubles down.
            await svc.submit_text("现在这套策略怎么样？", source="text")
            await wait_done(svc)
            note2 = captured[1][-1]
            assert "绝不要主动道歉" in note2["content"] and "错误的策略演出" in note2["content"]
            assert svc.messages[-1]["text"] == denial and "抱歉" not in svc.messages[-1]["text"]
            assert svc._circus.pending_pit_error is not None  # noqa: SLF001
            # Explicit accusation -> conditional apology delivered once, then cleared.
            mark = len(audio.events)
            await svc.submit_text("你刚才让我进站，现在位置全丢了，你搞错了！", source="text")
            await wait_done(svc)
            note3 = captured[2][-1]
            assert "已经明确抱怨" in note3["content"] and "承认上一次要求立刻进站是错的" in note3["content"]
            msg3 = svc.messages[-1]
            assert msg3["text"].startswith("抱歉，Charles") and "判断错了" in msg3["text"]
            assert any(e[0] == "speech" and "抱歉" in e[1] for e in audio.spoken(mark))
            assert svc._circus.pending_pit_error is None  # noqa: SLF001
        finally:
            await svc.shutdown()
    asyncio.run(run())


def test_service_bono_and_other_paths_are_not_affected_by_circus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        captured = install_fake_llm(monkeypatch, ["可以，George，box box，this lap。", "继续，Lewis，保持节奏。"])
        # Even a draw that would be silent/pit on Ferrari is ignored on Bono.
        svc, audio = make_service(tmp_path, "bono_mercedes", ScriptedRng([0.0001, 0.0001, 0.0001]))
        await svc.start()
        try:
            await svc.submit_text("我上一圈的圈速是多少？", source="voice", ack=True)
            await wait_done(svc)
            assert audio.spoken()[0][0] == "ack"
            assert any(e[0] == "speech" for e in audio.spoken())
            assert svc.messages[-1]["text"].startswith("可以，George")
            assert not svc.messages[-1].get("hidden_from_player")
            assert captured[0][-1]["role"] == "user" and captured[0][-1]["content"] == "我上一圈的圈速是多少？"
            assert svc._circus.pending_replay_text is None and svc._circus.pending_pit_error is None  # noqa: SLF001
            # Switching away from a Ferrari style discards hidden state/messages.
            await svc.update_settings({"dialogue_style": "adami_ferrari"})
            p = svc._circus.begin_turn(style_id="adami_ferrari", kind="reply", source="voice", ack=True, user_text="继续吗？")  # noqa: SLF001
            svc._circus.rng = ScriptedRng([0.001, 0.0, 0.99])  # noqa: SLF001
            p = svc._circus.begin_turn(style_id="adami_ferrari", kind="reply", source="voice", ack=True, user_text="继续吗？")  # noqa: SLF001
            svc._circus.complete_turn(p, msg_id="h1", full_text="隐藏回答")  # noqa: SLF001
            svc.messages.append({"id": "h1", "role": "assistant", "text": "隐藏回答", "hidden_from_player": True, "meta": {}})
            await svc.update_settings({"dialogue_style": "bozzi_ferrari"})
            assert svc._circus.pending_replay_text  # still inside Ferrari family
            await svc.update_settings({"dialogue_style": "gp_lambiase"})
            assert svc._circus.pending_replay_text is None and svc._circus.pending_pit_error is None  # noqa: SLF001
            assert all(not m.get("hidden_from_player") for m in svc.messages)
        finally:
            await svc.shutdown()
    asyncio.run(run())
