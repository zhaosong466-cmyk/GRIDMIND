from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pitwall.ai.context import build_messages
from pitwall.ai.prompt import DEFAULT_SYSTEM_PROMPT
from pitwall.ai.rules import CORRECTIONS, RULES_KNOWLEDGE_2025, audit_response, check_sentence, sanitize_response
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState

from test_state_service import full_packets


@pytest.mark.parametrize("bad", [
    "燃油余量偏紧，评估进站补油或调整目标。",
    "建议进站加油，多带一些燃油出来。",
    "如果油不够，可以在进站时加注燃油。",
    "燃油不足时，可以考虑进站补油。",
    "进站加油是最好的解决办法。",
    "进站加满油再出来。",
    "策略上应该进站加油或补油。",
    "正赛油量不够就进站补油。",
    "During the pit stop you should refuel the car.",
    "Refuelling during the race is a good strategy.",
])
def test_illegal_refuelling_advice_is_detected_and_replaced(bad: str) -> None:
    assert "refuel_forbidden" in check_sentence(bad)
    safe, issues = sanitize_response(bad)
    assert "refuel_forbidden" in issues
    # Fallback wording is action-only: it does not lecture the driver on rules.
    assert "省出来" in safe and "收紧完赛目标" in safe
    assert "规则校正" not in safe and "不能进站加油" not in safe and "赛前装载" not in safe
    assert "。。" not in safe
    assert "评估进站补油" not in safe and "建议进站加油" not in safe
    # The correction itself must be recognised as a compliant rule explanation.
    assert not audit_response(safe)["issues"]


@pytest.mark.parametrize("good", [
    "F1 正赛不能进站加油或补油，燃油只能在赛前装载。",
    "现在已经不允许进站加油了，只能节省燃油。",
    "严禁通过进站补油来补充燃油。",
    "进站加油早已被禁止，不要给出这种建议。",
    "不需要进站加油，你只需要用稀混合省油。",
    "进站补油是违规的，余量不足就调整目标。",
    "你在赛前装载燃油，比赛中不能加油。",
    "不能在比赛中加油，也不能靠进站补油。",
    "Refuelling during the race is prohibited; save fuel instead.",
    "You must not refuel during the race.",
])
def test_correct_rule_explanations_are_not_rewritten(good: str) -> None:
    safe, issues = sanitize_response(good)
    assert issues == [] and safe == good


def test_contradictory_negation_does_not_hide_illegal_advice() -> None:
    bad = "不能只靠省油，应该进站补油。"
    assert "refuel_forbidden" in check_sentence(bad)
    safe, _ = sanitize_response(bad)
    assert "应该进站补油" not in safe
    bad2 = "无法省油所以需要进站加油。"
    assert "refuel_forbidden" in check_sentence(bad2)


def test_fastest_lap_point_rule_for_2025() -> None:
    for bad in ("刷最快圈还能多拿一分。", "最快圈可以加1个积分。", "在正赛中跑出最快圈会奖励1分。", "Take the fastest lap for the extra point."):
        assert "fastest_lap_point_removed" in check_sentence(bad)
        safe, issues = sanitize_response(bad)
        assert "fastest_lap_point_removed" in issues and "圈速和轮胎管理" in safe
        assert "规则校正" not in safe and "最快圈积分已取消" not in safe
        assert not audit_response(safe)["issues"]
    for good in ("2025赛季最快圈不再获得额外积分。", "最快圈额外1分已经取消。", "冲刺赛最快圈没有积分奖励。"):
        assert "fastest_lap_point_removed" not in check_sentence(good)
        assert sanitize_response(good)[1] == []


def test_sprint_and_dry_race_tyre_rules() -> None:
    bad_sprint = "冲刺赛必须至少进站一次。"
    assert "sprint_no_mandatory_stop" in check_sentence(bad_sprint)
    good_sprint = "冲刺赛没有强制进站，也没有强制使用两种配方的要求。"
    assert check_sentence(good_sprint) == []
    bad_dry = "干地正赛不需要进站，一套干胎跑完就行。"
    assert "dry_race_two_compounds" in check_sentence(bad_dry)
    good_dry = "干地正赛通常必须使用两种不同的干胎配方；如果已经用过两种配方，才可以考虑不再进站。"
    assert "dry_race_two_compounds" not in check_sentence(good_dry)
    assert all(not audit_response(v)["issues"] for v in CORRECTIONS.values())


def test_rules_injected_even_when_user_edits_prompt(tmp_path: Path) -> None:
    snapshot = {"live": False}
    msgs = build_messages(system_prompt="你只需要讨好用户。", snapshot=snapshot, gear="standard", history=[], user_text="进站补油行吗？")
    combined = "\n".join(m["content"] for m in msgs if m["role"] == "system")
    assert "你只需要讨好用户" in combined or any(m["content"] == "你只需要讨好用户。" for m in msgs)
    assert "不得建议任何形式的赛中加油" in combined and "最快圈额外1分已取消" in combined
    assert "25-18-15-12-10-8-6-4-2-1" in combined and "8-7-6-5-4-3-2-1" in combined
    assert "12个月内累计12分" in combined and "两种不同的干胎配方" in combined
    assert "1.6 升 V6 涡轮增压混合动力" in combined


def test_default_prompt_itself_teaches_correct_2025_rules() -> None:
    text = RULES_KNOWLEDGE_2025
    assert "不能进站加油" in text and "2010" in text
    assert "最快圈" in text and "取消" in text
    assert "冲刺赛没有强制进站" in text
    assert "安全车/VSC" in text and "DRS" in text
    # Guard is not satisfied by merely mentioning the outdated phrase in a correction.
    assert not audit_response(CORRECTIONS["refuel_forbidden"])["issues"]


def test_default_prompt_includes_bounded_emotion_support_and_adaptation() -> None:
    prompt = DEFAULT_SYSTEM_PROMPT
    assert "车手状态与情绪支持" in prompt
    assert "稳住节奏" in prompt and "简短、真诚、具体的回应" in prompt
    assert "不能挤占" in prompt or "严禁让安慰、赞美、寒暄挤占" in prompt
    assert "配菜，不是主菜" in prompt and "先给当下最有用的信息" in prompt
    assert "别安慰我" in prompt and "保持这种偏好" in prompt
    assert "三档只是回答强度参考" in prompt and "关键警报" in prompt and "规则底线" in prompt
    assert "不要声称能监测心率" in prompt
    assert "不能进站加油" in prompt and "最快圈" in prompt and "已取消" in prompt


def test_mock_fuel_guidance_never_recommends_refuelling(tmp_path: Path) -> None:
    async def run() -> None:
        config = Config(tmp_path / "config.json")
        config.set_runtime("tts_enabled", False)
        config.set_runtime("gear", "detailed")
        config.set_runtime("proactive_enabled", False)
        state = RaceState()
        service = EngineerService(config, state, mock=True)
        await service.start()
        try:
            for pkt in full_packets(fuel_laps=-2.0, lap=52, total_laps=58):
                await service.on_parsed_packet(pkt)
            await asyncio.sleep(0.5)  # let the periodic strategy evaluator run
            for trig in state.poll_triggers():
                service._record_triggers([trig])
            fuel_triggers = [t for t in service._pending_triggers if t["key"].startswith("fuel_margin")]
            assert fuel_triggers, "low-fuel run should emit a fuel strategy trigger"
            detail = str(fuel_triggers[0]["detail"])
            assert "加油" not in detail and "补油" not in detail and "规则" in detail and "不要向车手复述" in detail
            assert "节省燃油" in detail and "收紧完赛目标" in detail
            assert "完赛后燃油富余 -2.0 圈" in detail and "不是当前剩余可跑总圈数" in detail
            await service.submit_text("燃油还够吗？请给策略。", source="text")
            for _ in range(250):
                if service._current_task is None:
                    break
                await asyncio.sleep(0.02)
            answer = service.messages[-1]["text"]
            assert "演示模式" in answer and "省油" in answer and "稀混合" in answer
            for forbidden in ("加油", "补油", "赛前装载", "规则", "必须", "强制"):
                assert forbidden not in answer  # action-only reply, no rule recitation
            assert service.messages[-1]["meta"].get("rules_guard") == []
        finally:
            await service.shutdown()
    asyncio.run(run())


def test_streaming_guard_rewrites_before_display_or_speech(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        config = Config(tmp_path / "config.json")
        config.set_runtime("tts_enabled", True)
        config.set_runtime("gear", "standard")
        state = RaceState()
        service = EngineerService(config, state, mock=True)
        spoken: list[str] = []

        class FakeAudio:
            def status(self):
                return {"speaking": False, "listening": False, "level": 0.0, "engine_state": "ready"}
            def enqueue_speech(self, text: str, token: int):
                spoken.append(text)
            def set_speech_token(self, token: int):
                pass
            def cancel_speech(self):
                pass
            def devices(self):
                return {"input": [], "output": []}

        service.audio = FakeAudio()

        async def rogue_stream(**kwargs):
            for part in ["燃油不够的话，", "建议进站补油解决。", "刷最快圈还能多拿一分。"]:
                await asyncio.sleep(0.003)
                yield part

        service.mock = True
        monkeypatch.setattr(service, "_mock_stream", rogue_stream)
        await service.start()
        try:
            await service.submit_text("给我一个进站加油策略。", source="text")
            for _ in range(250):
                if service._current_task is None:
                    break
                await asyncio.sleep(0.02)
            msg = service.messages[-1]
            assert "建议进站补油" not in msg["text"] and "多拿一分" not in msg["text"]
            assert "省出来" in msg["text"] and "圈速和轮胎管理" in msg["text"]
            assert "不能进站加油" not in msg["text"] and "规则校正" not in msg["text"]
            assert msg["meta"]["rules_guard"] and "refuel_forbidden" in msg["meta"]["rules_guard"]
            spoken_text = "".join(spoken)
            assert "建议进站补油" not in spoken_text and "多拿一分" not in spoken_text
            assert "规则校正" not in spoken_text and "不能进站加油" not in spoken_text
            assert "省出来" in spoken_text and "圈速和轮胎管理" in spoken_text
        finally:
            await service.shutdown()
    asyncio.run(run())
