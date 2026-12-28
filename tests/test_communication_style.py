from __future__ import annotations

import asyncio
from pathlib import Path

from pitwall.ai.context import build_messages
from pitwall.ai.prompt import DEFAULT_SYSTEM_PROMPT
from pitwall.ai.rules import RULES_KNOWLEDGE_2025
from pitwall.config import Config
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_state_service import full_packets


def test_prompt_is_expert_to_expert_mode_aware_and_not_teaching_basics() -> None:
    p = DEFAULT_SYSTEM_PROMPT
    assert "面对的是有经验的 F1 车手" in p
    assert "不讲解基础常识" in p and "出场圈暖胎、回场圈不飞驰" in p
    assert "先分清会话模式与圈种" in p
    assert "排位赛/计时赛不是正赛" in p
    assert "出场圈（Out Lap）是暖胎准备的准备圈，绝不要求车手像飞驰圈一样全力推" in p
    assert "每段对比当前最快、Q3 每圈全员排名、排位名次被对手刷新由本地计时程序直接播报" in p
    assert "lap_purpose" in p and "不要等飞驰圈结束后才补说飞驰圈开始前的准备" in p
    assert "排位赛飞驰圈期间保持安静，不主动闲聊打断" in p
    assert "不要例行播报引擎内部部件磨损" in p
    assert "正常范围的温度/胎压、引擎转速与遥测通道读数" in p
    assert "出站交通只在真正做进站决策时提" in p
    assert "没有在讨论进站就不要提出站交通" in p
    assert "不要每句话都公式化地挂上“出站窗口/车阵/暖胎”" in p
    assert "少而准，不念教案、不刷存在感" in p
    assert "能用一句说清就不要铺成教科书" in p
    # Natural probabilistic language stays allowed.
    assert "大概、大概率、很可能、我觉得、我预计" in p
    assert "不要叠甲" in p and "不要把数据权限限制逐项念给车手" in p
    assert "【内部规则不对外复述】" in p
    assert "都是你用来筛选合法建议的后台护栏，不是给车手的台词" in p
    assert "只给动作和判断" in p and "规则留在心里，不要输出" in p
    assert "只有车手明确问某个规则是什么" in p
    assert "数据缺失、过期、被遥测权限限制或明显异常时直说" not in p
    # Rules and emotion-support guardrails remain.
    assert "正赛和冲刺赛都不能进站加油" in p
    assert "情绪支持是配菜，不是主菜" in p
    r = RULES_KNOWLEDGE_2025
    assert "先遵守会话模式与圈种" in r and "出场圈/回场圈不能当飞驰圈" in r
    assert "允许依据遥测、概率和比赛经验预测" in r and "不要重复免责声明" in r
    assert "不能进站加油" in r
    assert "【内部规则，禁止向车手复述】" in r
    assert "是内部合法性护栏，不是给车手的台词" in r
    assert "只有车手明确问" in r


def test_race_context_has_traffic_clue_only_when_relevant_and_no_low_value_wear() -> None:
    state = RaceState()
    for pkt in full_packets(fuel_laps=18.0):
        state.apply(pkt)
    ctx = build_messages(system_prompt="自定义角色", snapshot=state.snapshot(), gear="standard", history=[], user_text="出站交通怎么样")[1]["content"]
    assert "【会话模式：正赛/冲刺赛】" in ctx
    assert "出站交通估算线索" in ctx
    assert "只有这次真的要给进站/留赛道/undercut/安全车进站等决定时" in ctx
    assert "不需要每句都提出站交通" in ctx
    assert "工程师口吻底线" in ctx
    assert "不堆叠免责声明" in ctx and "大概/大概率" in ctx
    # Background-only power-unit component wear, setup recital and motion-excerpt are not shoved into every prompt.
    for noise in ("engine_mguh", "engine_mguk", "engine_tc_wear", "engine_ice", "玩家本车高精度运动数据摘要", "引擎温度"):
        assert noise not in ctx
    assert "车损与故障：" not in ctx  # low-level minor damage is not recited; only significant damage appears
    assert "燃油（正赛口径）：油量" in ctx and "MFD 显示完赛后富余 +18.0 圈" in ctx
    assert "所有规则与限制只供内部筛选建议" in ctx and "不要向车手复述条文" in ctx


def test_mock_out_lap_question_and_proactive_strategy_predict_traffic(tmp_path: Path) -> None:
    async def collect(service: EngineerService, **kw) -> str:
        return "".join([part async for part in service._mock_stream(**kw)])  # noqa: SLF001

    async def run() -> None:
        cfg = Config(tmp_path / "style-config.json")
        cfg.set_runtime("tts_enabled", False)
        cfg.set_runtime("proactive_enabled", False)
        state = RaceState()
        for pkt in full_packets(lap=10, total_laps=58):
            state.apply(pkt)
        svc = EngineerService(cfg, state, mock=True)
        reply = await collect(svc, kind="reply", trigger=None, user_text="现在进站的话，出站交通怎么样？")
        assert "大概率" in reply and ("车阵" in reply or "慢车" in reply)
        assert "出站第一圈" in reply and "更倾向" in reply
        assert "不是出站后的实时位置" not in reply
        assert "无法给" not in reply and "看不到实时" not in reply and "不能百分百" not in reply
        assert not any(x in reply for x in ("加油", "补油", "规则", "两配方", "强制"))
        proactive = await collect(svc, kind="proactive", trigger={"label": "策略检查点 · 第 10 圈前后", "detail": "综合评估轮胎衰减、燃油余量与进站窗口"}, user_text=None)
        assert "出站" in proactive and "大概率" in proactive and ("车阵" in proactive or "被反超" in proactive)
        assert "无法给" not in proactive
    asyncio.run(run())
