from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

from pitwall.ai.context import build_race_context
from pitwall.audio.asr import LocalASR, normalize_language
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_state_service import feed, full_packets


def _race_state(fuel_value: float) -> RaceState:
    state = RaceState()
    feed(state, full_packets(fuel_laps=fuel_value, lap=10, total_laps=58), 1_700_000_000.0)
    return state


def test_race_fuel_is_surplus_after_finish_not_laps_remaining() -> None:
    state = _race_state(18.0)
    snap = state.snapshot(1_700_000_000.2)
    t, p = snap["telemetry"], snap["player"]
    assert snap["session"]["mode"] == "race"
    assert p["fuel_surplus_laps"] == 18.0 and p["fuel_laps_remaining"] is None
    assert p["fuel_data_basis"] == "race_surplus_after_finish"
    # 58 - 10 + 1 = 49 laps remaining including current lap; +18 surplus => ~67 laps available.
    assert p["fuel_laps_available"] == 67.0 and t["fuel_laps"] == 67.0
    assert t["fuel_surplus_laps"] == 18.0 and t["fuel_laps_remaining"] is None
    # Healthy positive surplus must never trigger a fuel-saving alert.
    ts = feed(state, full_packets(fuel_laps=18.0, lap=10, total_laps=58), 1_700_000_010.0)
    assert not any(t0["key"].startswith("fuel_margin") for t0 in ts)
    ctx = build_race_context(snap, gear="standard")
    assert "燃油（正赛口径）" in ctx and "MFD 显示完赛后富余 +18.0 圈" in ctx
    assert "不是当前剩余可跑总圈数" in ctx and "绝对不要再减去距完赛圈数" in ctx
    assert "只有富余偏低/为负或持续快速下降接近零时才建议节油" in ctx


def test_race_negative_or_tiny_surplus_triggers_alert_with_explicit_surplus_wording() -> None:
    state = RaceState()
    ts = feed(state, full_packets(fuel_laps=-0.5, lap=10, total_laps=58), 1_700_000_000.0)
    trig = [t for t in ts if t["key"].startswith("fuel_margin")]
    assert trig, "negative race surplus means fuel deficit and must alert"
    detail = trig[0]["detail"]
    assert "完赛后燃油富余 -0.5 圈" in detail and "正值是跑完全程后多出的余量，负值是缺口" in detail
    assert "不是当前剩余可跑总圈数" in detail
    assert trig[0]["data"]["fuel_surplus_laps"] == -0.5 and trig[0]["data"]["fuel_data_basis"] == "race_surplus_after_finish"
    assert "节省燃油" in detail and "把能省下的油稳出来" not in detail  # trigger prompt only; mock reply tested separately
    positive = RaceState()
    pts = feed(positive, full_packets(fuel_laps=2.5, lap=10, total_laps=58), 1_700_000_000.0)
    assert not any(t["key"].startswith("fuel_margin") for t in pts)


def test_qualifying_fuel_remains_laps_fuel_can_run_and_context_differs_from_race() -> None:
    state = RaceState()
    pkts = copy.deepcopy(full_packets(fuel_laps=3.2, lap=5, total_laps=58))
    for pkt in pkts:
        if pkt["packet_id"] == 1:
            pkt["data"]["m_sessionType"] = 5
    feed(state, pkts, 1_700_000_000.0)
    snap = state.snapshot(1_700_000_000.2)
    assert snap["session"]["mode"] == "qualifying"
    t, p = snap["telemetry"], snap["player"]
    assert p["fuel_laps_remaining"] == 3.2 and p["fuel_surplus_laps"] is None
    assert p["fuel_laps_available"] == 3.2 and p["fuel_data_basis"] == "remaining_laps_of_fuel"
    assert t["fuel_laps"] == 3.2 and t["fuel_surplus_laps"] is None
    assert not any(x["key"].startswith("fuel_margin") for x in state.poll_triggers(1_700_000_000.8))
    ctx = build_race_context(snap, gear="standard")
    assert "燃油（排位/练习口径）" in ctx and "剩余燃油还能跑 3.2 圈" in ctx
    assert "完赛后富余" not in ctx and "不要套用正赛省油" in ctx


def test_mock_fuel_answer_uses_race_surplus_or_qualifying_remaining(tmp_path: Path) -> None:
    async def collect(service: EngineerService) -> str:
        return "".join([piece async for piece in service._mock_stream(kind="reply", trigger=None, user_text="燃油还够吗？")])  # noqa: SLF001

    async def run() -> None:
        cfg = Config(tmp_path / "config.json")
        cfg.set_runtime("tts_enabled", False)
        cfg.set_runtime("proactive_enabled", False)
        healthy = EngineerService(cfg, _race_state(2.5), mock=True)
        reply_ok = await collect(healthy)
        assert "完赛后燃油富余 +2.5 圈" in reply_ok and "不需要刻意省油" in reply_ok
        tight = EngineerService(cfg, _race_state(-0.5), mock=True)
        reply_tight = await collect(tight)
        assert "完赛后燃油富余 -0.5 圈" in reply_tight and "省油" in reply_tight and "稀混合" in reply_tight
    asyncio.run(run())


def test_asr_defaults_to_auto_preserve_language_and_old_zh_default_migrates(tmp_path: Path) -> None:
    assert Config(tmp_path / "fresh.json").get("asr_language") == "auto"
    assert normalize_language("auto") is None and normalize_language("en") == "en"
    asr = LocalASR(model_dir=tmp_path / "missing-model")
    assert asr.language == "auto" and normalize_language(asr.language) is None
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"asr_language": "zh", "llm_api_key": "sk-keep-asr", "dialogue_style": "bono_mercedes_en"}), encoding="utf-8")
    cfg = Config(legacy)
    assert cfg.get("asr_language") == "auto" and cfg.get("llm_api_key") == "sk-keep-asr"
    assert json.loads(legacy.read_text(encoding="utf-8"))["asr_language"] == "auto"
    explicit_en = tmp_path / "explicit-en.json"
    explicit_en.write_text(json.dumps({"asr_language": "en"}), encoding="utf-8")
    assert Config(explicit_en).get("asr_language") == "en"  # explicit non-legacy choice untouched
