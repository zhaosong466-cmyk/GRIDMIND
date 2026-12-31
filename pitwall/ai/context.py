"""Turn the normalized race snapshot into a compact, grounded engineer brief.

Raw UDP frames are frequent and repetitive. Only decision-relevant state and
trends are rendered here, keeping latency/token cost low while preserving all
facts an engineer needs for the current call.
"""
from __future__ import annotations

from typing import Any

from ..config import GEAR_CONFIG
from .rules import RULES_KNOWLEDGE_2025


def _num(v: Any, fmt: str = ".1f", default: str = "未知") -> str:
    if v is None or isinstance(v, bool):
        return default
    try:
        return format(float(v), fmt)
    except (TypeError, ValueError):
        return default


def _int(v: Any, default: str = "未知") -> str:
    if v is None or isinstance(v, bool):
        return default
    try:
        return str(int(v))
    except (TypeError, ValueError):
        return default


def _lap(v: Any) -> str:
    if v is None:
        return "—"
    try:
        s = float(v)
    except (TypeError, ValueError):
        return "—"
    if s <= 0:
        return "—"
    m = int(s // 60)
    return f"{m}:{s - m * 60:06.3f}"


def _gap(v: Any) -> str:
    if v is None:
        return "未知"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "未知"
    if abs(x) < 0.0005:
        return "0.000s"
    return f"{x:+.3f}s"


def _safe(text: Any, limit: int = 40) -> str:
    s = str(text or "").replace("<", "‹").replace(">", "›").replace("\n", " ").replace("\r", " ")
    return " ".join(s.split())[:limit]


def _bool(v: Any, yes: str = "是", no: str = "否") -> str:
    return yes if v else no


_TRACK_VISIBLE_CODES = {"COLL", "SCAR", "RDFL", "CHQF", "LGOT", "STLG", "OVTK"}
_RACE_CONTROL_CODES = {"PENA", "DTSV", "SGSV", "DRSD", "DRSE", "RTMT", "FTLP", "RCWN", "TMPT", "SPTP", "FLBK"}
_TELEMETRY_CODES = {"DMG", "ERS", "FUEL", "TYRE", "WX", "PIT", "STRATEGY", "DRS"}
_TIMING_CODES = {"LAP", "SECTOR", "Q3RANK", "POSITION", "QUALI", "LINK"}


def trigger_provenance(trigger: dict[str, Any]) -> tuple[str, str]:
    """Classify an internal trigger so the model never mistakes it for driver speech.

    Returns (machine_source, Chinese source/handling note). The event is always
    system-originated; these categories only guide how naturally to phrase it.
    """
    code = str(trigger.get("code") or "").upper()
    data = trigger.get("data") if isinstance(trigger.get("data"), dict) else {}
    event_code = str(data.get("event_code") or "").upper()
    code = code or event_code
    if trigger.get("direct"):
        return "fixed_script", "本地固定播报脚本输出（不是车手发言）"
    if code in _TRACK_VISIBLE_CODES:
        return "track_visible", "赛道/赛会现场可见事件（可从现场或转播画面看到；不是车手报告的）"
    if code in _RACE_CONTROL_CODES or event_code:
        return "race_control", "赛会/计时/车队数据事件（来自官方系统或遥测；不是车手发言）"
    if code in _TELEMETRY_CODES:
        return "car_telemetry", "赛车/车队遥测数据（来自传感器或车队系统；不是车手肉眼报告）"
    if code in _TIMING_CODES:
        return "session_timing", "计时/会话数据（来自计时系统；不是车手发言）"
    return "system_event", "系统内部事件（不是车手发言）"


def build_race_context(snapshot: dict[str, Any], gear: str = "standard", trigger: dict[str, Any] | None = None) -> str:
    """Render a bounded textual snapshot (typically 400–900 Chinese tokens)."""
    gear_cfg = GEAR_CONFIG.get(gear, GEAR_CONFIG["standard"])
    lines: list[str] = []
    if not snapshot or not snapshot.get("live"):
        status = "尚未收到 F1 25 UDP 遥测。请提醒车手确认游戏内 UDP Telemetry 已开启、格式为 2025、端口匹配；没有遥测时不要假装看见比赛。"
        lines.append(status)
    else:
        age = snapshot.get("data_age_s")
        stale = snapshot.get("stale")
        lines.append(
            f"遥测：{'已过期' if stale else '实时'}，距最后数据包 {_num(age, '.2f')} 秒；"
            f"已收到包 ID {snapshot.get('packets_seen', [])}。"
        )
        if stale:
            lines.append("注意：遥测已中断/过期，以下缓存仅作历史参考，必须明确告知无法确认当前赛况。")

        s = snapshot.get("session", {})
        p = snapshot.get("player", {})
        mode = s.get("mode", "unknown")
        phase_label = p.get("lap_phase_label") or p.get("driver_status") or "未知"
        if mode in {"qualifying", "time_trial"}:
            mode_rule = (
                f"【会话模式：{s.get('mode_label', '排位赛')} · 最高优先级】这不是正赛。只围绕单圈表现与准备："
                "飞驰圈推进/分段损失、出场圈准备（暖胎、刹车、交通窗口）、回场圈、赛道演进、赛道限制与单圈节奏。"
                "禁止套用正赛逻辑：不谈省油、长距离保胎、进站窗口、出站交通、正赛进站/安全车策略、被超车防守或赛车名次损失；不要讲基础常识。"
                f"本轮遥测圈种 driverStatus =「{phase_label}」——{p.get('lap_purpose', '按当前状态判断')}。"
                "严格按此刻圈种说话：出场圈/回场圈不是飞驰圈，绝不能按飞驰圈建议全力推；只有「飞驰圈」才是单圈推进；"
                "「在赛道」且未明确前不要武断当作飞驰圈。不要事后才补飞驰圈开始前的准备事项，也不要像还在暖胎圈那样给已经开始的飞驰圈讲准备。"
                "若历史里刚通报排位名次被对手刷新，那只是排位顺序变化，回应也只围绕自己的单圈与下一轮准备。"
                "飞驰圈进行中的分段/单圈即时数据由本地计时播报，不由你主动闲聊；你只答直接问题或关键赛会信息。"
            )
        elif mode == "practice":
            mode_rule = (
                f"【会话模式：练习赛 · 最高优先级】这不是正赛，当前圈种 driverStatus =「{phase_label}」（{p.get('lap_purpose', '按当前状态判断')}）。"
                "只围绕练习/测试项目、单圈与长距离计划、出场圈准备、赛道限制、天气和可靠性；不套用正赛进站/安全车/名次损失话术，不讲常识。"
            )
        elif mode == "race":
            mode_rule = (
                "【会话模式：正赛/冲刺赛】正赛策略适用（轮胎、燃油、ERS、进站窗口、交通、安全车）。"
                "只在确实给出进站/留赛道/undercut/延长赛道或安全车进站决定时，用一句自然的话预判出站窗口，不必每句都谈。"
            )
        else:
            mode_rule = "【会话模式未确认】先只根据可见遥测说话，不要假设是正赛或排位赛；不确定时简短问一句或给通用单圈提醒。"
        lines.append(mode_rule)
        session_line = [
            f"会话：{_safe(s.get('type'), 18)}",
            f"当前第 {_int(p.get('lap'), '?')} 圈" + (f"/共 {_int(p.get('total_laps'), '?')} 圈" if s.get("total_laps") else ""),
        ]
        if s.get("track_length_m"):
            session_line.append(f"赛道长约 {_int(s.get('track_length_m'))} m（ID {s.get('track_id')}）")
        if s.get("session_time_left_s"):
            session_line.append(f"剩余时间约 {_int(s.get('session_time_left_s'))} s")
        lines.append("；".join(session_line) + "。")
        env_line = (
            f"环境：天气 {s.get('weather', '未知')}，气温 {_num(s.get('air_temp_c'), '.0f')}℃，赛道 {_num(s.get('track_temp_c'), '.0f')}℃，"
            f"预计降雨概率 {_num(s.get('rain_pct'), '.0f')}%（{s.get('forecast_accuracy', '—')}预报）。"
        )
        forecast = s.get("forecast") or []
        upcoming = [f for f in forecast if isinstance(f, dict) and 0 <= int(f.get("in_min", 0)) <= 45][:4]
        if upcoming:
            samples = []
            for f in upcoming:
                rain = f.get("rain_pct")
                part = f"+{f.get('in_min')}min {f.get('weather')}"
                if rain is not None:
                    part += f"(雨{_num(rain, '.0f')}%)"
                samples.append(part)
            env_line += " 预报：" + "；".join(samples) + "。"
        lines.append(env_line)
        if mode == "race":
            sc_line = (
                f"赛会：安全车/VSC 状态 {s.get('safety_car', '未知')}，本场实体SC {_int(s.get('num_safety_car_periods'), '?')} 次、"
                f"VSC {_int(s.get('num_vsc_periods'), '?')} 次、红旗 {_int(s.get('num_red_flag_periods'), '?')} 次；"
                f"玩家车辆旗语 {p.get('flags', '未知')}，游戏暂停 {_bool(s.get('game_paused'))}。"
            )
        else:
            sc_line = f"赛会：玩家车辆旗语 {p.get('flags', '未知')}，红旗/阶段中断计数 {_int(s.get('num_red_flag_periods'), '0')}；游戏暂停 {_bool(s.get('game_paused'))}。"
        lines.append(sc_line)
        if p.get("pit_status_id"):
            lines.append(f"进站状态：{p.get('pit_status')}；维修区限速 {_num(s.get('pit_speed_limit_kph'), '.0f')} km/h。")

        # Player / car focus
        pline = [
            f"车手：{_safe(p.get('team'), 24)} 的 {_safe(p.get('name'), 24)}（玩家车辆索引 {p.get('index')}）",
            f"当前 P{_int(p.get('position'), '?')}/{_int(p.get('total_cars'), '?')}",
            f"当前圈种 {phase_label}",
        ]
        if p.get("grid_position"):
            pline.append(f"发车位 P{_int(p.get('grid_position'))}")
        pline += [
            f"距前车 {_gap(p.get('gap_ahead_s'))}，距后车 {_gap(p.get('gap_behind_s'))}，距领跑者 {_gap(p.get('gap_leader_s'))}",
            f"上一圈 {_lap(p.get('last_lap_s'))}，当前圈已跑 {_num(p.get('current_lap_s'), '.2f')} s，个人最快 {_lap(p.get('best_lap_s'))}",
        ]
        lines.append("；".join(pline) + "。")
        sec = p.get("sectors_s", {}) or {}
        s1, s2 = sec.get("s1"), sec.get("s2")
        if s1 is not None or s2 is not None:
            lines.append(f"最近计时段：S1 {_num(s1, '.3f')} s，S2 {_num(s2, '.3f')} s；本圈状态 {p.get('driver_status', '未知')}，圈无效 {_bool(p.get('current_lap_invalid'))}。")
        if mode == "race":
            pit_info = [
                f"已进站 {_int(p.get('num_pit_stops'), '0')} 次",
                f"上次停站计时 {_num(p.get('pit_stop_timer_s'), '.1f')} s" if p.get("pit_stop_timer_s") is not None else "",
                f"累计时间罚时 {_int(p.get('penalties_s'), '0')} s",
                f"未执行罚时 {_int(p.get('unserved_penalties'), '0')} 项",
                f"警告 {_int(p.get('warnings'), '0')} 次",
            ]
            lines.append("进站与罚时：" + "，".join(x for x in pit_info if x) + "。")
            pw = snapshot.get("pit_window") or {}
            if pw.get("ideal_lap") or pw.get("latest_lap"):
                lines.append(f"当前策略窗口：理想进站第 {pw.get('ideal_lap') or '?'} 圈，最晚第 {pw.get('latest_lap') or '?'} 圈，预计出站名次 P{pw.get('rejoin_position') or '?'}。")
        else:
            other_info = [
                f"罚时/处罚 {_int(p.get('penalties_s'), '0')}",
                f"未执行罚时项 {_int(p.get('unserved_penalties'), '0')}" if p.get("unserved_penalties") else "",
                f"警告 {_int(p.get('warnings'), '0')} 次" if p.get("warnings") else "",
                f"本场已进站 {_int(p.get('num_pit_stops'), '0')} 次（练习/排位常规进出，不作正赛策略解读）",
            ]
            lines.append("纪律与常规停站：" + "，".join(x for x in other_info if x) + "。")

        # Tyres, fuel, ERS
        tyres = p.get("tyres", {}) or {}
        wear = tyres.get("wear_pct") or []
        wt = tyres.get("surface_temp_c") or []
        it = tyres.get("inner_temp_c") or []
        wp = tyres.get("pressure_psi") or []
        bl = tyres.get("blister_pct") or []
        bt = tyres.get("brake_temp_c") or []
        order = "RL/RR/FL/FR"
        def _range(vals: list[Any], unit: str) -> str:
            nums = [float(v) for v in vals if isinstance(v, (int, float))]
            if not nums:
                return "未知"
            lo, hi = min(nums), max(nums)
            return f"{lo:.0f}{unit}" if abs(hi - lo) < 0.5 else f"{lo:.0f}–{hi:.0f}{unit}"
        tyre_line = (
            f"轮胎：{p.get('tyre', '未知')}，胎龄 {_int(p.get('tyre_age_laps'), '?')} 圈；"
            f"磨损（仅RL/RR/FL/FR）{wear if wear else '未知'}%；表温 {_range(wt, '℃')}，内温 {_range(it, '℃')}，"
            f"胎压 {_range(wp, ' psi')}，起泡最大 {max(bl) if bl else '未知'}%；刹车最高 {max(bt) if bt else '未知'}℃。"
        )
        lines.append(tyre_line)
        fuel_base = (
            f"油量 {_num(p.get('fuel_kg'), '.1f')} kg"
            + (f"/容量 {_num(p.get('fuel_capacity_kg'), '.1f')} kg" if p.get("fuel_capacity_kg") is not None else "")
            + f"，混合比 {p.get('fuel_mix', '未知')}"
        )
        if mode == "race":
            if p.get("fuel_surplus_laps") is not None:
                fuel_line = (
                    f"燃油（正赛口径）：{fuel_base}，MFD 显示完赛后富余 {float(p['fuel_surplus_laps']):+.1f} 圈"
                    "【这是跑完全程后的富余/缺口圈数，不是当前剩余可跑总圈数；正值=富余，负值=缺口，"
                    "绝对不要再减去距完赛圈数，也不要把正数当成当前余量极少】"
                )
                if p.get("total_laps") and p.get("lap"):
                    laps_left = max(1, int(p["total_laps"]) - int(p["lap"]) + 1)
                    fuel_line += f"；距完赛约 {laps_left} 圈"
                if p.get("fuel_laps_available") is not None:
                    fuel_line += f"，按当前油量预计还能跑约 {_num(p.get('fuel_laps_available'), '.1f')} 圈"
                fuel_line += "。只有富余偏低/为负或持续快速下降接近零时才建议节油；富余健康时不要提醒省油。"
            else:
                fuel_line = f"燃油（正赛口径）：{fuel_base}；完赛后燃油富余额不可用（可能受遥测权限限制），不要猜测或当作余量极少。"
            lines.append(fuel_line)
        else:
            if p.get("fuel_laps_remaining") is not None:
                lines.append(
                    f"燃油（排位/练习口径）：{fuel_base}，MFD 显示当前剩余燃油还能跑 {_num(p.get('fuel_laps_remaining'), '.1f')} 圈"
                    "【这是单车/剩余燃油可跑圈数，只用于本次出场/单圈燃油规划；不是正赛完赛富余，也不要套用正赛省油或轮胎策略】。"
                )
            else:
                lines.append(f"燃油（排位/练习口径）：{fuel_base}；剩余可跑圈数不可用，不要猜测。")
        ers_line = f"ERS 可用储能 {_num(p.get('ers_pct'), '.0f')}%，部署模式 {p.get('ers_mode', '未知')}。"
        lines.append(ers_line)

        # Inputs, setup, damage
        lines.append(
            f"驾驶与设定：车速 {_int(p.get('speed_kph'), '?')} km/h，{_int(p.get('gear'), '?')} 挡，{_int(p.get('rpm'), '?')} RPM，"
            f"油门 {_num((p.get('throttle') or 0) * 100, '.0f')}%，刹车 {_num((p.get('brake') or 0) * 100, '.0f')}%，"
            f"转向 {_num(p.get('steer'), '.2f')}，建议挡 {_int(p.get('suggested_gear'), '?')}，DRS {'开' if p.get('drs') else '关'}"
            f"（允许 {_bool(p.get('drs_allowed'))}，距激活点 {_int(p.get('drs_activation_distance_m'), '?')} m）；"
            f"TC {p.get('tc', '未知')}，ABS {_bool(p.get('abs'))}，前刹偏置 {_int(p.get('front_brake_bias_pct'), '?')}%。"
        )
        dmg = p.get("damage") or {}
        bad = []
        for k, v in dmg.items():
            # Low-level power-unit component wear is background engineering data,
            # not something the race engineer should recite every lap.
            if k.startswith("engine_") and k.endswith("_wear_pct"):
                continue
            if k.endswith("_pct") and isinstance(v, (int, float)) and v >= 15:
                bad.append(f"{k[:-4]}={_num(v, '.0f')}%")
            elif k.endswith(("fault", "blown", "seized")) and v:
                bad.append(k + "=是")
        engine_temp = p.get("engine_temp_c")
        hot_engine = isinstance(engine_temp, (int, float)) and engine_temp >= 125
        if bad or hot_engine:
            extra_temp = f"，引擎温度 {_int(engine_temp)}℃" if hot_engine else ""
            lines.append("需留意的车损/故障：" + ("，".join(bad) if bad else "无显著结构损伤") + extra_temp + "。")
        hist = p.get("history") or {}
        recent = hist.get("recent_laps") or []
        if recent:
            laps_txt = "，".join(f"L{x['lap']} {_lap(x.get('time_s'))}{'' if x.get('valid', True) else '(无效)'}" for x in recent[-4:])
            lines.append("最近完成圈：" + laps_txt + "。")
        sets = p.get("tyre_sets") or []
        if sets:
            grouped: dict[str, int] = {}
            for x in sets:
                grouped[x["compound"]] = grouped.get(x["compound"], 0) + 1
            lines.append("可用轮胎套组（节选）：" + "，".join(f"{k}×{v}" for k, v in grouped.items()) + "。")
        if hist.get("latest_stint"):
            st = hist["latest_stint"]
            lines.append(f"最近轮胎段：{st.get('compound')}，结束圈 {st.get('end_lap')}。")

        # Compact timing tower for the whole active field.
        cars = snapshot.get("cars") or []
        if cars:
            lines.append("全场实时次序（仅列有效字段；未知表示数据未提供）：")
            max_cars = 22
            for c in cars[:max_cars]:
                gap = c.get("gap_leader_s")
                gap_s = "领先" if c.get("position") == 1 and (gap is None or abs(gap) < 0.001) else _gap(gap)
                marker = "★玩家 " if c.get("is_player") else ""
                parts = [f"{marker}P{c.get('position') or '?'} {_safe(c.get('name'), 22)}"]
                if c.get("team"):
                    parts.append(_safe(c.get("team"), 20))
                parts.append(gap_s)
                if c.get("tyre") and c.get("tyre") != "未知":
                    age = c.get("tyre_age_laps")
                    parts.append(f"{c.get('tyre')}/{age if age is not None else '?'}圈")
                if c.get("num_pit_stops") is not None:
                    parts.append(f"进站{c.get('num_pit_stops')}次")
                if c.get("last_lap_s"):
                    parts.append(f"上圈{_lap(c.get('last_lap_s'))}")
                if c.get("pit_status") == 1:
                    parts.append("正在进站")
                elif c.get("pit_status") == 2:
                    parts.append("在维修区")
                if c.get("current_lap_invalid"):
                    parts.append("圈无效")
                if c.get("gap_ahead_s") is not None and c.get("position") not in (None, 0, 1):
                    parts.append(f"距前车{float(c['gap_ahead_s']):.3f}s")
                lines.append(" | ".join(parts))
            if len(cars) > 1 and mode == "race":
                lines.append(
                    "出站交通估算线索：以上是当前名次、前后间距与进站状态，不是出站后的既成事实。"
                    "只有这次真的要给进站/留赛道/undercut/安全车进站等决定时，才用这些差距、常规停站损失和轮胎差估算"
                    "出站大概率落到哪片车阵、会否被挡住或得到干净空气，一两句话说明即可；不需要每句都提出站交通。"
                )
        if trigger:
            source_key, source_note = trigger_provenance(trigger)
            lines.append(
                "内部触发事件：" + _safe(trigger.get("label"), 80) + "；" + _safe(trigger.get("detail"), 260)
                + f"（优先级 {trigger.get('priority', 'medium')}；来源={source_key}；{source_note}）"
            )
    lines.append(
        f"回答档位：{gear_cfg['label']}（{gear_cfg['english']}）；目标：{gear_cfg['target_chars']}；风格：{gear_cfg['tone_rule']} "
        "这是内部参考，不要对车手念出档位、字数或格式要求。"
    )
    lines.append(
        "工程师口吻底线：以专业车手为对象，直接回答与判断，不说基础常识、不念后台损耗数据、不堆叠免责声明；"
        "没有直接测量的情况用自然的概率表达（大概/大概率/我预计/我倾向/约），不以“看不到”代替结论。"
        "先遵守本轮的会话模式与圈种规则；只有确实要给出正赛进站/留赛道等决定时，才自然带一句出站交通预判。"
        "所有规则与限制只供内部筛选建议，不要向车手复述条文或免责声明（例如不要主动提禁加油、积分/轮胎/罚则规定）；"
        "需要拒绝某种不合规做法时直接给合规的动作建议，只有车手明确问规则时才解释。"
    )
    return "<race_state>\n" + "\n".join(lines) + "\n</race_state>"


def build_messages(
    *, system_prompt: str, snapshot: dict[str, Any], gear: str, history: list[dict[str, str]],
    user_text: str | None = None, trigger: dict[str, Any] | None = None,
    career_context: str | None = None, style_block: str = "",
    hidden_note: str | None = None,
) -> list[dict[str, str]]:
    """Build the chat completion request sent to the OpenAI-compatible endpoint."""
    context = build_race_context(snapshot, gear=gear, trigger=trigger)
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt.strip()},
        # Fixed, non-editable baseline: stays effective even when the user
        # rewrites the persona prompt or the model has outdated rule memories.
        {"role": "system", "content": RULES_KNOWLEDGE_2025 + "\n\n" + context},
    ]
    if career_context:
        messages.append({"role": "system", "content": career_context})
    if style_block and style_block.strip():
        messages.append({"role": "system", "content": style_block.strip()})
    # Bounded multi-turn memory; avoid repeating proactive bulletins as if user spoke.
    for item in history[-8:]:
        role = item.get("role")
        content = str(item.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content[:1600]})
    if trigger is not None:
        source_key, source_note = trigger_provenance(trigger)
        messages.append({
            # Internal event-bus turn, NOT a driver utterance. Keeping the user
            # role for this used to make models answer "Copy, mate" as if the
            # driver had reported a crash/yellow flag/safety car themselves.
            "role": "system",
            "content": (
                "【内部系统事件 → 工程师；driver_spoke=false；不是车手发言，也不是车手发送的无线电】"
                f"来源={source_key}（{source_note}）。\n"
                "现在请按当前档位主动向车手说一段即时工程师提醒。"
                f"事件：{trigger.get('label')}。背景：{trigger.get('detail')}。\n"
                "措辞约束：绝不要以 Copy / Copy that / Roger / Received / 收到 / 明白 等应答式话语开头，也不要暗示是车手告诉你的。"
                "赛道可见事件可自然说看到了/看见（英文如 I saw that / We can see that）；纯遥测/计时数据用数据显示/Our numbers show 一类的表达。"
                "只依据遥测，优先给最有用的结论与下一步；若信息不足，直说正在观察什么。不要重复最近已说过的建议，不要问候或复述上下文标签。"
            ),
        })
    elif user_text is not None:
        messages.append({"role": "user", "content": user_text})
    if hidden_note and hidden_note.strip():
        # Appended last for recency. Used only by the announced Ferrari show
        # director; ordinary styles never pass this argument.
        messages.append({"role": "system", "content": hidden_note.strip()})
    return messages
