"""Race-state aggregation, deterministic engineer triggers and compact snapshots.

The parser turns wire packets into plain dictionaries. This module is the only
place that knows how those fields combine into a race picture; both the AI
context builder and the UI consume ``snapshot()`` rather than raw packets.
"""
from __future__ import annotations

import copy
import math
import threading
import time
import uuid
from collections import Counter, deque
from typing import Any, Iterable

CAR_COUNT = 22

WEATHER_LABELS = {0: "晴", 1: "少云", 2: "阴", 3: "小雨", 4: "大雨", 5: "暴雨"}
SESSION_TYPES = {
    0: "未知", 1: "练习赛 P1", 2: "练习赛 P2", 3: "练习赛 P3", 4: "短练习赛",
    5: "排位赛 Q1", 6: "排位赛 Q2", 7: "排位赛 Q3", 8: "短排位赛", 9: "单圈排位赛",
    # F1 25 UDP official SessionType enum (2025 / 2026 Season Pack):
    # 10-14 are Sprint Qualifying / Sprint Shootout sessions, NOT the race.
    10: "冲刺排位赛 Q1", 11: "冲刺排位赛 Q2", 12: "冲刺排位赛 Q3",
    13: "短冲刺排位赛", 14: "单圈冲刺排位赛",
    15: "正赛", 16: "正赛 R2", 17: "正赛 R3", 18: "计时赛",
}
RACE_SESSION_HINTS = {"正赛", "冲刺赛", "正赛 R2", "正赛 R3"}
QUALIFYING_HINTS = ("排位赛", "短排位赛", "冲刺排位赛")
LAP_PHASE_BY_DRIVER_STATUS = {0: "garage", 1: "flying_lap", 2: "in_lap", 3: "out_lap", 4: "on_track"}
LAP_PHASE_LABELS = {"garage": "车库", "flying_lap": "飞驰圈", "in_lap": "回场圈", "out_lap": "出场圈", "on_track": "在赛道"}
LAP_PURPOSE_LABELS = {
    "garage": "在车库，尚未出场，不是任何计时圈",
    "flying_lap": "飞驰圈：当前就是单圈全力推进圈",
    "in_lap": "回场圈：冷却/回场，不是飞驰圈，不要求全力推",
    "out_lap": "出场圈：暖胎与准备的准备圈，不是飞驰圈，不要求全力推",
    "on_track": "在赛道：未给出明确飞驰状态，按当前模式谨慎判断，不自动当作飞驰圈",
}
MODE_LABELS = {"race": "正赛", "qualifying": "排位赛", "practice": "练习赛", "time_trial": "计时赛", "unknown": "未知会话"}
FLAG_LABELS = {-1: "未知", 0: "无", 1: "绿旗", 2: "蓝旗", 3: "黄旗", 4: "红旗"}
FLAG_LABELS_SHORT = {-1: "未知", 0: "无", 1: "绿旗", 2: "蓝旗", 3: "黄旗", 4: "红旗"}
SAFETY_CAR_LABELS = {0: "无", 1: "实体安全车", 2: "虚拟安全车 VSC", 3: "编队圈"}
PIT_STATUS_LABELS = {0: "在赛道", 1: "正在进站", 2: "在维修区"}
DRIVER_STATUS_LABELS = {0: "车库", 1: "飞驰圈", 2: "回场圈", 3: "出场圈", 4: "在赛道"}
FUEL_MIX_LABELS = {0: "稀混合", 1: "标准混合", 2: "浓混合", 3: "最浓混合"}
ERS_MODE_LABELS = {0: "无部署", 1: "标准部署", 2: "飞驰圈部署", 3: "超车部署"}
TC_LABELS = {0: "关闭", 1: "中", 2: "全开"}
RESULT_STATUS_LABELS = {0: "无效", 1: "不活跃", 2: "活跃", 3: "完赛", 4: "DNF", 5: "取消资格", 6: "未分类", 7: "退赛"}
COMPOUND_NAMES = {
    7: "半雨胎", 8: "全雨胎", 9: "中性胎测试", 10: "软胎测试", 11: "硬胎测试",
    16: "C5 软胎", 17: "C4", 18: "C3", 19: "C2", 20: "C1", 21: "C0", 22: "C6",
}
VISUAL_COMPOUND_NAMES = {16: "软胎", 17: "中性胎", 18: "硬胎", 7: "半雨胎", 8: "全雨胎"}
TEAM_NAMES = {
    0: "Mercedes", 1: "Ferrari", 2: "Red Bull Racing", 3: "Williams", 4: "Aston Martin",
    5: "Alpine", 6: "Racing Bulls", 7: "Kick Sauber", 8: "Haas", 9: "McLaren", 10: "Cadillac",
}
PENALTY_TYPES = {0: "Drive through", 1: "Stop-go", 2: "网格罚退", 3: "时间罚时", 4: "警告", 5: "取消资格", 6: "禁用维修区", 7: "多次违规", 8: "未执行罚时", 9: "未执行停站罚时", 10: "未执行发车格罚时", 11: "未执行车手罚时", 12: "未执行超级驾照罚分", 13: "未执行维修区罚时"}
RETIREMENT_REASONS = {0: "无效", 1: "退赛", 2: "完赛", 3: "终极大伤", 4: "不活跃", 5: "圈数不足", 6: "黑旗", 7: "红旗", 8: "机械故障", 9: "跳过", 10: "模拟"}

PRIORITY_WEIGHT = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


def _f(value: Any, default: float | None = None) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _d(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _l(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _parts_time_s(ms_part: Any, minutes_part: Any) -> float | None:
    """Convert split uint16 ms + uint8 minutes values into seconds."""
    ms, minutes = _f(ms_part), _f(minutes_part)
    if ms is None or minutes is None:
        return None
    total_ms = minutes * 60000.0 + ms
    return total_ms / 1000.0 if total_ms > 0 else None


def compound_label(actual: Any, visual: Any = None) -> str:
    a, v = _i(actual, -1), _i(visual, -1)
    name = COMPOUND_NAMES.get(a) or VISUAL_COMPOUND_NAMES.get(v) or ("未知配方" if a < 0 and v < 0 else f"配方#{a}")
    visual_name = VISUAL_COMPOUND_NAMES.get(v)
    if a in {16, 17, 18} and visual_name and visual_name not in name:
        return f"{name}（标注{visual_name}）"
    return name


def _fmt_lap(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "—"
    minutes = int(seconds // 60)
    rem = seconds - minutes * 60
    return f"{minutes}:{rem:06.3f}"


def _sanitize_name(raw: Any) -> str:
    if isinstance(raw, bytes):
        raw = raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    text = str(raw or "").replace("\x00", "").strip()
    return "".join(ch for ch in text if ch.isprintable())[:40] or "未知车手"


def _team_label(team_id: Any, my_team: Any = 0) -> str:
    tid = _i(team_id, -1)
    if _i(my_team) == 1:
        return "My Team"
    return TEAM_NAMES.get(tid, f"车队 #{tid}" if tid >= 0 else "未知车队")


def _slug_key(text: str) -> str:
    return " ".join(str(text).split()).lower()


def session_mode_from_label(label: str) -> str:
    label = str(label or "")
    if label in RACE_SESSION_HINTS:
        return "race"
    if "计时赛" in label:
        return "time_trial"
    if any(hint in label for hint in QUALIFYING_HINTS):
        return "qualifying"
    if "练习" in label:
        return "practice"
    return "unknown"


class RaceState:
    """Thread-safe, bounded memory repository for one live F1 25 session."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._triggers: deque[dict[str, Any]] = deque(maxlen=64)
        self._last_packet_at: float | None = None
        self._packet_count = 0
        self._session_reset()

    # ------------------------------------------------------------------ state
    def _session_reset(self) -> None:
        self.session_uid: str | None = None
        self.player_index = 0
        self.secondary_index = 255
        self._raw: dict[int, dict[str, Any]] = {}
        self._packet_counts: Counter[int] = Counter()
        self._last_at: dict[int, float] = {}
        self._latest: dict[str, dict[str, Any]] = {}
        self._history: dict[int, dict[str, Any]] = {}
        self._tyre_sets: dict[int, dict[str, Any]] = {}
        self._lap_positions: dict[int, dict[str, Any]] = {}
        self._final: dict[str, Any] = {}
        self._lobby: dict[str, Any] = {}
        self._time_trial: dict[str, Any] = {}
        self._motion_ex: dict[str, Any] = {}
        self._observed_last_lap: dict[int, int] = {}
        self._observed_best_lap: dict[int, int] = {}
        self._q_last_session_type_id: int | None = None
        self._reset_qualifying_tracking()
        self.button_status = 0
        self.button_status_at: float | None = None
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=48)
        self._prev: dict[str, Any] = {}
        self._latched: set[str] = set()
        self._dedupe: dict[str, float] = {}
        self._session_ready_emitted = False
        self._last_trigger_poll = 0.0

    def _reset_qualifying_tracking(self) -> None:
        # Single-lap timing helpers for qualifying/time trial. These never feed
        # race strategy; they only compare valid single-lap sectors and grid order.
        self._q_sector_best: dict[int, float | None] = {1: None, 2: None, 3: None}
        self._q_current_lap: int | None = None
        self._q_lap_flying = False
        self._q_seen_raw: dict[int, int | None] = {1: None, 2: None}
        self._q_lap_s: dict[int, float | None] = {1: None, 2: None}
        self._q_positions: dict[int, int] = {}

    def reset(self) -> None:
        with self._lock:
            self._session_reset()
            self._triggers.clear()

    # --------------------------------------------------------------- ingestion
    def apply(self, parsed: dict[str, Any] | None, received_at: float | None = None) -> list[dict[str, Any]]:
        """Merge one parsed packet. Returns newly generated immediate triggers."""
        if not isinstance(parsed, dict):
            return []
        now = time.time() if received_at is None else float(received_at)
        header = _d(parsed.get("header"))
        pid = _i(parsed.get("packet_id", header.get("m_packetId", -1)), -1)
        if pid < 0 or pid > 15:
            return []
        data = _d(parsed.get("data"))
        with self._lock:
            uid = str(header.get("m_sessionUID", self.session_uid or ""))
            if self.session_uid is None or (uid and uid != self.session_uid):
                self._session_reset()
                self.session_uid = uid or "unknown"
                self._last_packet_at = now
            self._packet_count += 1
            self._packet_counts[pid] += 1
            self._last_at[pid] = now
            self._last_packet_at = max(self._last_packet_at or now, now)
            if "m_playerCarIndex" in header:
                idx = _i(header.get("m_playerCarIndex"), 0)
                if 0 <= idx < CAR_COUNT:
                    self.player_index = idx
            if "m_secondaryPlayerCarIndex" in header:
                self.secondary_index = _i(header.get("m_secondaryPlayerCarIndex"), 255)
            self._raw[pid] = parsed
            self._latest[str(pid)] = data
            if pid == 1:
                tid = _i(data.get("m_sessionType"), -1)
                if self._q_last_session_type_id is not None and tid != self._q_last_session_type_id:
                    self._reset_qualifying_tracking()
                    # Q1/Q2/Q3 (and practice segments) may share one session UID;
                    # reset lap baselines so the first lap of the new segment is
                    # not mistaken for an already-completed lap / carried PB.
                    self._observed_last_lap.clear()
                    self._observed_best_lap.clear()
                    self._prev.pop("driver_status", None)
                self._q_last_session_type_id = tid
            if pid == 3:
                self._handle_event(data, header, now)
            elif pid == 11:
                self._ingest_history(data)
            elif pid == 12:
                self._ingest_tyre_sets(data)
            elif pid == 15:
                self._ingest_lap_positions(data)
            elif pid == 8:
                self._final = data
            elif pid == 9:
                self._lobby = data
            elif pid == 14:
                self._time_trial = data
            elif pid == 13:
                self._motion_ex = data
            elif pid == 2:
                self._update_observed_laps(data, now)
            elif pid == 4:
                self._update_observed_players(data)
            if pid != 3:
                self._immediate_periodic(pid, data, now)
            return self.poll_triggers(now)

    def _update_observed_players(self, data: dict[str, Any]) -> None:
        self._prev["participants_count"] = _i(data.get("m_numActiveCars"), 0)

    def _update_observed_laps(self, data: dict[str, Any], now: float) -> None:
        rows = _l(data.get("lap_data"))
        idx = self.player_index
        if idx >= len(rows):
            return
        row = _d(rows[idx])
        last_ms = _i(row.get("m_lastLapTimeInMS"), 0)
        if last_ms <= 0:
            return
        old = self._observed_last_lap.get(idx)
        if old is not None and last_ms != old:
            best = self._observed_best_lap.get(idx)
            is_best = best is None or 0 < last_ms < best
            if is_best:
                self._observed_best_lap[idx] = last_ms
            mode = self._session_mode()
            lap_no = _i(row.get("m_currentLapNum"), 0)
            if mode == "race":
                self._emit_trigger(
                    "lap_complete", "high" if is_best else "low",
                    "个人最快圈" if is_best else "完成一圈",
                    f"上一圈 {_fmt_lap(last_ms / 1000.0)}" + ("，刷新个人最快" if is_best else ""),
                    code="LAP", tone="good" if is_best else "info", now=now,
                    data={"lap_time_s": last_ms / 1000.0, "is_best": is_best}, dedupe_s=1.5,
                )
                if not is_best and lap_no > 0 and lap_no % 3 == 0:
                    self._emit_trigger(
                        f"strategy_checkpoint_{lap_no}", "medium", f"策略检查点 · 第 {lap_no} 圈前后",
                        "综合评估轮胎衰减、燃油余量与进站窗口，给出一条当前最有价值的建议。",
                        code="STRATEGY", tone="info", now=now, dedupe_s=10.0,
                    )
            elif mode in {"qualifying", "time_trial"}:
                # Qualifying/time-trial lap events are handled by the local
                # timing announcer (sector relation, Q3 order, position drops).
                # Do not also feed a generic LLM "lap complete/PB" prompt:
                # that caused redundant chatter after the timed callouts.
                self._finish_qualifying_lap(row, last_ms, now)
            else:
                # Practice: only personal-best improvements are worth a voice cue.
                self._emit_trigger(
                    "practice_best" if is_best else "practice_lap_complete",
                    "high" if is_best else "low",
                    "练习赛个人最快" if is_best else "完成一圈",
                    f"上一圈 {_fmt_lap(last_ms / 1000.0)}" + ("，刷新个人最快" if is_best else "") + "。结合当前练习/测试项目判断，不要套用正赛策略。",
                    code="LAP", tone="good" if is_best else "info", now=now,
                    data={"lap_time_s": last_ms / 1000.0, "is_best": is_best}, dedupe_s=1.5,
                )
        self._observed_last_lap[idx] = last_ms

    def _ingest_history(self, data: dict[str, Any]) -> None:
        car = _i(data.get("m_carIdx"), -1)
        if 0 <= car < CAR_COUNT:
            self._history[car] = copy.deepcopy(data)
            # History can contain a better personal best than observed samples.
            for lap in self._history_laps(data):
                ms = _i(lap.get("time_ms"), 0)
                if ms > 0 and lap.get("valid", True):
                    old = self._observed_best_lap.get(car)
                    if old is None or ms < old:
                        self._observed_best_lap[car] = ms
                for sec in (1, 2, 3):
                    s = lap.get(f"s{sec}_s")
                    if isinstance(s, (int, float)) and s > 0 and lap.get(f"s{sec}_valid", True) and self._session_mode() in {"qualifying", "time_trial"}:
                        cur = self._q_sector_best.get(sec)
                        if cur is None or s < cur:
                            self._q_sector_best[sec] = float(s)

    def _ingest_tyre_sets(self, data: dict[str, Any]) -> None:
        car = _i(data.get("m_carIdx"), -1)
        if 0 <= car < CAR_COUNT:
            self._tyre_sets[car] = copy.deepcopy(data)

    def _ingest_lap_positions(self, data: dict[str, Any]) -> None:
        start = _i(data.get("m_lapStart"), 0)
        self._lap_positions[start] = copy.deepcopy(data)

    # --------------------------------------------------------------- raw accessors
    def _latest_list(self, key: str, list_keys: Iterable[str], max_len: int = CAR_COUNT) -> list[dict[str, Any]]:
        candidates = list_keys if isinstance(list_keys, str) else list(list_keys)
        # Search newest packet objects first.
        data = next((v for k, v in self._latest.items() if isinstance(v, dict)), {})
        # The primary container key comes from the merged latest dictionary.
        for container in candidates:
            rows = _l(data.get(container))
            if rows:
                return [_d(r) for r in rows[:max_len]]
        for pid in "0123456789":
            raw = _d(self._latest.get(pid))
            for container in candidates:
                rows = _l(raw.get(container))
                if rows:
                    return [_d(r) for r in rows[:max_len]]
        return []

    def _packet_data(self, pid: int) -> dict[str, Any]:
        return _d(self._latest.get(str(pid)))

    def _cars_container(self, pid: int, key: str, default_key: str | None = None) -> list[dict[str, Any]]:
        data = self._packet_data(pid)
        rows = data.get(key)
        if not rows and default_key:
            rows = data.get(default_key)
        # Some parsers keep legacy / alternate container names.
        if not rows and isinstance(data.get("cars"), list):
            rows = data.get("cars")
        return [_d(r) for r in _l(rows)]

    # ---------------------------------------------------------------- events
    def _handle_event(self, data: dict[str, Any], header: dict[str, Any], now: float) -> None:
        code = str(data.get("event_code") or data.get("m_eventStringCode") or "").strip("\x00 ").upper()
        if not code:
            return
        details = _d(data.get("details") or data.get("event_details") or data.get("m_eventDetails"))
        if code == "BUTN":
            # In-game controller/wheel button status is an input signal for
            # PTT (DualSense etc. natively), not a race event / AI trigger.
            self.button_status = _i(details.get("buttonStatus"), 0) & 0xFFFFFFFF
            self.button_status_at = now
            return
        mode = self._session_mode()
        # Race-only race-control chatter must not leak into qualifying,
        # practice or time trial (overtakes/positions/SC/DRS notifications).
        if mode != "race" and code in {"OVTK", "RCWN", "DRSE", "DRSD", "TMPT", "STLG", "LGOT", "CHQF", "SCAR"}:
            return
        labels = {
            "SSTA": ("会话开始", "info"), "SEND": ("会话结束", "info"), "FTLP": ("最快圈", "good"),
            "RTMT": ("车手退赛", "warn"), "DRSE": ("DRS 已启用", "good"), "DRSD": ("DRS 已禁用", "info"),
            "TMPT": ("队友进入维修区", "info"), "CHQF": ("格子旗挥动", "good"), "RCWN": ("比赛胜者产生", "good"),
            "PENA": ("赛会处罚", "danger"), "SPTP": ("测速点触发", "info"), "STLG": ("发车灯亮起", "info"),
            "LGOT": ("发车灯熄灭 · 起跑", "good"), "DTSV": ("Drive Through 已执行", "warn"),
            "SGSV": ("Stop-Go 已执行", "warn"), "FLBK": ("触发闪回", "info"), "BUTN": ("按键状态", "info"),
            "RDFL": ("红旗", "danger"), "OVTK": ("完成超车", "good"), "SCAR": ("安全车事件", "warn"),
            "COLL": ("发生碰撞", "danger"),
        }
        label, tone = labels.get(code, (code, "info"))
        player = self.player_index
        priority = "low"
        ai = False
        detail = ""
        dedupe_s = 0.8
        key_suffix = ""
        if code == "FTLP":
            vidx = _i(details.get("vehicleIdx"), -1)
            lap_s = _f(details.get("lapTime"))
            who = self._car_name(vidx)
            detail = f"{who} 创造最快圈" + (f" {_fmt_lap(lap_s)}" if lap_s and lap_s > 0 else "")
            priority = "high" if vidx == player else "medium"
            ai = True
            key_suffix = str(vidx)
        elif code == "RTMT":
            vidx = _i(details.get("vehicleIdx"), -1)
            reason = RETIREMENT_REASONS.get(_i(details.get("reason"), 0), "原因未知")
            detail = f"{self._car_name(vidx)}：{reason}"
            priority = "high" if vidx == player else "low"
            ai = vidx == player or _i(details.get("reason")) in (3, 8)
            key_suffix = str(vidx)
        elif code == "DRSD":
            reason_map = {0: "湿滑赛道", 1: "安全车出动", 2: "红旗", 3: "未达最低圈数"}
            detail = "原因：" + reason_map.get(_i(details.get("reason")), str(details.get("reason")))
            priority = "medium"
            ai = reason_map.get(_i(details.get("reason"))) == "安全车出动"
        elif code == "DRSE":
            detail = "赛会已允许使用 DRS"
            priority = "low"
        elif code == "TMPT":
            vidx = _i(details.get("vehicleIdx"), -1)
            detail = f"{self._car_name(vidx)} 的队友进入维修区"
            priority = "low"
            ai = vidx == player and self._is_race()
        elif code == "RCWN":
            vidx = _i(details.get("vehicleIdx"), -1)
            detail = f"{self._car_name(vidx)} 赢得比赛"
            priority = "medium"
            ai = vidx == player
            key_suffix = str(vidx)
        elif code == "PENA":
            vidx = _i(details.get("vehicleIdx"), -1)
            ptype = PENALTY_TYPES.get(_i(details.get("penaltyType")), f"类型 {details.get('penaltyType')}")
            infraction = _i(details.get("infringementType"))
            lap = _i(details.get("lapNum"))
            detail = f"{self._car_name(vidx)} 被罚：{ptype}（违规类型 {infraction}，发生圈 {lap}）"
            priority = "high" if vidx == player else "medium"
            ai = vidx == player
            key_suffix = f"{vidx}:{ptype}:{lap}"
            dedupe_s = 2.0
        elif code == "SPTP":
            vidx = _i(details.get("vehicleIdx"), -1)
            speed = _f(details.get("speed"))
            detail = f"{self._car_name(vidx)} 测速点 {speed:.1f} km/h" if speed is not None else "测速点成绩已更新"
            priority = "low"
            key_suffix = f"{vidx}:{lap if False else round(speed or 0)}"
        elif code == "STLG":
            lights = _i(details.get("numLights"), 0)
            detail = f"当前亮起 {lights} 组发车灯"
            priority = "low"
        elif code == "LGOT":
            priority = "high"
            ai = True
            detail = "五盏红灯熄灭，比赛正式开始；关注起步后的位置、轮胎与安全车窗口。"
            dedupe_s = 5.0
        elif code in {"DTSV", "SGSV"}:
            vidx = _i(details.get("vehicleIdx"), -1)
            stop = _f(details.get("stopTime"))
            detail = f"{self._car_name(vidx)} 的 {label} 已执行" + (f"，停站 {stop:.2f} 秒" if stop else "")
            priority = "high" if vidx == player else "low"
            ai = vidx == player
            key_suffix = str(vidx)
        elif code == "FLBK":
            detail = "比赛回退到较早帧，重新评估当前赛况"
            priority = "medium"
            ai = True
            dedupe_s = 4.0
        elif code == "RDFL":
            priority = "critical"
            ai = True
            detail = ("红旗出示！赛道暂时中断，留意赛会通知与进站/换胎机会。" if mode == "race"
                      else "红旗出示！本阶段中断，留意赛会通知与重新出场时间，保持轮胎和刹车状态。")
            dedupe_s = 8.0
        elif code == "OVTK":
            overtaker = _i(details.get("overtakingVehicleIdx"), -1)
            victim = _i(details.get("beingOvertakenVehicleIdx"), -1)
            detail = f"{self._car_name(overtaker)} 超越 {self._car_name(victim)}"
            if player in {overtaker, victim}:
                priority = "high"
                ai = True
                label = "车手完成超车" if player == overtaker else "车手被超越"
            else:
                priority = "low"
            key_suffix = f"{overtaker}:{victim}"
        elif code == "SCAR":
            sc_type = _i(details.get("safetyCarType"), 0)
            ev_type = _i(details.get("eventType"), 0)
            type_label = {0: "无", 1: "实体安全车", 2: "虚拟安全车", 3: "编队圈"}.get(sc_type, "安全车")
            event_label = {0: "出动", 1: "返回中", 2: "已返回", 3: "恢复比赛"}.get(ev_type, "状态变化")
            label = f"{type_label} · {event_label}"
            priority = "high" if ev_type in (0, 1) else "medium"
            ai = True
            detail = (
                "安全车出动：进站损失显著降低，立即评估换胎与进站窗口，同时留意赛道条件与重启节奏。"
                if ev_type == 0 and sc_type == 1
                else "虚拟安全车出动：进站损失降低，评估是否有机会进站以及需要保持的差距。"
                if ev_type == 0 and sc_type == 2
                else "赛会状态变化，重新评估节奏、轮胎温度与策略窗口。"
            )
            key_suffix = f"{sc_type}:{ev_type}"
            dedupe_s = 4.0
        elif code == "COLL":
            a = _i(details.get("vehicle1Idx"), -1)
            b = _i(details.get("vehicle2Idx"), -1)
            detail = f"{self._car_name(a)} 与 {self._car_name(b)} 发生碰撞"
            if player in {a, b}:
                priority = "critical"
                ai = True
                label = "车手发生碰撞"
                detail += "；留意车损、翼片、轮胎与是否需进站检查。"
            else:
                priority = "medium"
            key_suffix = ":".join(sorted([str(a), str(b)]))
            dedupe_s = 2.0
        elif code == "SSTA":
            detail = "新会话遥测开始"
            priority = "info"
        elif code == "SEND":
            detail = "会话已结束"
            priority = "low"
        elif code == "BUTN":
            button = _i(details.get("buttonStatus"), 0)
            detail = "按键状态变化（方向/车队无线电等输入）"
            label = "按键状态"
            priority = "info"
            key_suffix = str(button)
        elif code == "CHQF":
            detail = "格子旗挥动，比赛进入收尾"
            priority = "medium"
            ai = True
        if not detail:
            detail = " / ".join(f"{k}={v}" for k, v in details.items() if v is not None)
        if code == "SSTA":
            # Session ready is emitted once the key telemetry packets are present.
            ai = False
        event = {
            "id": uuid.uuid4().hex[:10],
            "t": now,
            "code": code,
            "label": label,
            "detail": detail,
            "tone": tone,
            "priority": priority,
            "ai": ai,
        }
        self._recent_events.append(event)
        if ai and priority != "info":
            key = "safety_car" if code == "SCAR" else f"event:{code}:{key_suffix}"
            self._emit_trigger(
                key, priority, label, detail, code=code, tone=tone, now=now,
                data={"event_code": code, "event_label": label, "event_detail": detail},
                dedupe_s=dedupe_s, from_event=True,
            )

    def _car_name(self, idx: int) -> str:
        if idx is None or idx < 0 or idx >= CAR_COUNT:
            return "未知车辆"
        parts = _l(self._packet_data(4).get("participants"))
        if idx < len(parts):
            name = _sanitize_name(_d(parts[idx]).get("m_name"))
            if name != "未知车手":
                return f"{name}（#{idx}）"
        return f"车辆 #{idx}"

    def _driver_display_name(self, idx: int, *, language: str = "zh") -> str:
        parts = _l(self._packet_data(4).get("participants"))
        if 0 <= idx < len(parts):
            name = _sanitize_name(_d(parts[idx]).get("m_name"))
            if name and name != "未知车手":
                return name
        if language == "en":
            return f"Car {idx + 1}"
        return f"车辆 {idx + 1}"

    def _is_q3(self) -> bool:
        label = SESSION_TYPES.get(_i(self._packet_data(1).get("m_sessionType"), -1), "")
        return "Q3" in str(label).upper()

    @staticmethod
    def _sector_raw_ms(row: dict[str, Any], sec: int) -> int:
        ms = _i(row.get(f"m_sector{sec}TimeMSPart"), 0)
        minutes = _i(row.get(f"m_sector{sec}TimeMinutesPart"), 0)
        return max(0, minutes) * 60000 + max(0, ms)

    @staticmethod
    def _sector_compare_text(sec: int, sector_s: float, previous_best: float | None, *, language: str = "zh") -> str:
        if language == "en":
            base = f"Sector {sec}: {sector_s:.3f} seconds."
            if previous_best is None:
                return f"{base} That's the fastest sector so far."
            delta = float(previous_best) - float(sector_s)
            if delta > 0.0005:
                return f"{base} That's {delta:.3f} faster than the current fastest."
            if delta < -0.0005:
                return f"{base} That's {abs(delta):.3f} slower than the current fastest."
            return f"{base} Matches the current fastest."
        ordinal = {1: "第一段", 2: "第二段", 3: "第三段"}.get(sec, f"第 {sec} 段")
        if previous_best is None:
            return f"{ordinal} {sector_s:.3f} 秒，暂时是当前最快。"
        delta = float(previous_best) - float(sector_s)
        if delta > 0.0005:
            return f"{ordinal} {sector_s:.3f} 秒，比当前最快快 {delta:.3f} 秒。"
        if delta < -0.0005:
            return f"{ordinal} {sector_s:.3f} 秒，比当前最快慢 {abs(delta):.3f} 秒。"
        return f"{ordinal} {sector_s:.3f} 秒，追平当前最快。"

    def _observe_qualifying_live(self, row: dict[str, Any], driver_status: int, now: float) -> None:
        """Track the current lap's actual phase and S1/S2 completions from LapData."""
        if self._session_mode() not in {"qualifying", "time_trial"}:
            return
        lap_no = _i(row.get("m_currentLapNum"), 0)
        raw_s1 = self._sector_raw_ms(row, 1)
        raw_s2 = self._sector_raw_ms(row, 2)
        if self._q_current_lap is None:
            self._q_current_lap = lap_no
            self._q_lap_flying = driver_status == 1
            self._q_seen_raw = {1: raw_s1 or None, 2: raw_s2 or None}
            self._q_lap_s = {1: None, 2: None}
            return
        if lap_no != self._q_current_lap:
            # A new lap just began; baseline existing fields so the previous
            # lap's sector times are never re-announced as the new lap's split.
            self._q_current_lap = lap_no
            self._q_lap_flying = driver_status == 1
            self._q_seen_raw = {1: raw_s1 or None, 2: raw_s2 or None}
            self._q_lap_s = {1: None, 2: None}
            return
        if driver_status == 1:
            self._q_lap_flying = True
        for sec, raw in ((1, raw_s1), (2, raw_s2)):
            prev = self._q_seen_raw.get(sec)
            if raw <= 0:
                continue
            if raw == prev:
                continue
            self._q_seen_raw[sec] = raw
            sec_s = raw / 1000.0
            if not self._q_lap_flying or sec_s <= 0.5 or sec_s >= 300:
                continue
            self._q_lap_s[sec] = sec_s
            best = self._q_sector_best.get(sec)
            phrase = self._sector_compare_text(sec, sec_s, best)
            phrase_en = self._sector_compare_text(sec, sec_s, best, language="en")
            ordinal = "第一段" if sec == 1 else "第二段"
            tid = _i(self._packet_data(1).get("m_sessionType"), -1)
            self._emit_trigger(
                f"q_sector{sec}_{tid}_{lap_no}_{raw}", "high", f"{ordinal} · 与当前最快对比", phrase,
                label_en=f"Sector {sec} - vs current fastest", detail_en=phrase_en,
                code="SECTOR", tone="good" if best is None or sec_s <= best else "info", now=now,
                data={"sector": sec, "sector_time_s": sec_s, "previous_best_s": best, "lap": lap_no},
                dedupe_s=2.0, direct=True,
            )
            if best is None or sec_s < best:
                self._q_sector_best[sec] = sec_s

    def _finish_qualifying_lap(self, row: dict[str, Any], last_ms: int, now: float) -> None:
        """On lap completion, announce S3 vs best (if it was a flying lap) and Q3 order."""
        mode = self._session_mode()
        if mode not in {"qualifying", "time_trial"}:
            return
        lap_no = _i(row.get("m_currentLapNum"), 0)
        last_s = last_ms / 1000.0
        tid = _i(self._packet_data(1).get("m_sessionType"), -1)
        was_flying = bool(self._q_lap_flying)
        s1 = self._q_lap_s.get(1)
        s2 = self._q_lap_s.get(2)
        # Fallback to the completing packet when LapData carries this lap's
        # completed S1/S2 values directly.
        if was_flying and s1 is None:
            raw1 = self._sector_raw_ms(row, 1)
            if 0 < raw1 < last_ms:
                s1 = raw1 / 1000.0
        if was_flying and s2 is None:
            raw2 = self._sector_raw_ms(row, 2)
            if 0 < raw2 < last_ms:
                s2 = raw2 / 1000.0
        if was_flying and s1 is not None and s2 is not None and (s1 + s2) < last_s:
            s3 = last_s - s1 - s2
            if 0.5 < s3 < 300:
                best = self._q_sector_best.get(3)
                phrase = self._sector_compare_text(3, s3, best)
                phrase_en = self._sector_compare_text(3, s3, best, language="en")
                self._emit_trigger(
                    f"q_sector3_{tid}_{lap_no}_{last_ms}", "high", "第三段 · 与当前最快对比", phrase,
                    label_en="Sector 3 - vs current fastest", detail_en=phrase_en,
                    code="SECTOR", tone="good" if best is None or s3 <= best else "info", now=now,
                    data={"sector": 3, "sector_time_s": s3, "previous_best_s": best, "lap": lap_no},
                    dedupe_s=2.0, direct=True,
                )
                if best is None or s3 < best:
                    self._q_sector_best[3] = s3
        if mode == "qualifying" and self._is_q3():
            lap_rows = _l(self._packet_data(2).get("lap_data"))
            ranked: list[tuple[int, str]] = []
            ranked_en: list[tuple[int, str]] = []
            for i, raw_row in enumerate(lap_rows[:CAR_COUNT]):
                rr = _d(raw_row)
                pos = _i(rr.get("m_carPosition"), 0)
                if pos > 0:
                    name = self._driver_display_name(i)
                    name_en = self._driver_display_name(i, language="en")
                    if i == self.player_index:
                        name += "（你）"
                        name_en += " (you)"
                    ranked.append((pos, name))
                    ranked_en.append((pos, name_en))
            if ranked:
                ranked.sort(key=lambda x: x[0])
                ranked_en.sort(key=lambda x: x[0])
                line = "Q3 当前排名：" + "，".join(f"P{p} {name}" for p, name in ranked) + "。"
                line_en = "Q3 current order: " + ", ".join(f"P{p} {name}" for p, name in ranked_en) + "."
                self._emit_trigger(
                    f"q3_rank{tid}_{lap_no}_{last_ms}", "high", "Q3 全员当前排名", line,
                    label_en="Q3 current order", detail_en=line_en,
                    code="Q3RANK", tone="info", now=now, dedupe_s=2.0, direct=True,
                )

    def _track_qualifying_positions(self, rows: list[Any], now: float) -> None:
        mode = self._session_mode()
        if mode != "qualifying":
            return
        cur: dict[int, int] = {}
        for i, raw_row in enumerate(rows[:CAR_COUNT]):
            pos = _i(_d(raw_row).get("m_carPosition"), 0)
            if pos > 0:
                cur[i] = pos
        if not cur:
            return
        if not self._q_positions:
            self._q_positions = cur
            return
        old = self._q_positions
        pidx = self.player_index
        old_p, new_p = old.get(pidx), cur.get(pidx)
        if old_p and new_p and new_p > old_p:
            climbers: list[tuple[int, int]] = []
            for i, new_pos in cur.items():
                if i == pidx:
                    continue
                old_pos = old.get(i)
                if old_pos and new_pos < old_pos and new_pos < new_p and old_pos >= old_p:
                    climbers.append((new_pos, i))
            climbers.sort(key=lambda x: x[0])
            names = [self._driver_display_name(i) for _, i in climbers]
            names_en = [self._driver_display_name(i, language="en") for _, i in climbers]
            if len(names) == 1:
                text = f"{names[0]} 提升了成绩，把你挤到了 P{new_p}。"
                text_en = f"{names_en[0]} has improved and dropped you to P{new_p}."
            elif names:
                text = f"{'、'.join(names)} 提升了成绩，把你挤到了 P{new_p}。"
                joined = names_en[0] if len(names_en) == 1 else (
                    f"{names_en[0]} and {names_en[1]}" if len(names_en) == 2
                    else ", ".join(names_en[:-1]) + f" and {names_en[-1]}"
                )
                text_en = f"{joined} have improved and dropped you to P{new_p}."
            else:
                text = f"你的排位名次下降到了 P{new_p}。"
                text_en = f"You have dropped to P{new_p} in qualifying."
            tid = _i(self._packet_data(1).get("m_sessionType"), -1)
            self._emit_trigger(
                f"q_posdrop{tid}_{int(now * 1000)}_{old_p}_{new_p}", "high", f"排位名次下降 · P{old_p}→P{new_p}", text,
                label_en=f"Qualifying position drop - P{old_p} to P{new_p}", detail_en=text_en,
                code="POSITION", tone="warn", now=now,
                data={"from": old_p, "to": new_p, "climbers": names, "direct": True},
                dedupe_s=1.0, direct=True,
            )
        self._q_positions = cur

    def is_race(self) -> bool:
        with self._lock:
            return self._is_race()

    def _is_race(self) -> bool:
        label = SESSION_TYPES.get(_i(self._packet_data(1).get("m_sessionType"), -1), "")
        return label in RACE_SESSION_HINTS

    def _session_mode(self) -> str:
        label = SESSION_TYPES.get(_i(self._packet_data(1).get("m_sessionType"), -1), "")
        return session_mode_from_label(label)

    # --------------------------------------------------------------- triggers
    def _emit_trigger(
        self, key: str, priority: str, label: str, detail: str, *, code: str = "RACE",
        tone: str = "info", now: float | None = None, data: dict[str, Any] | None = None,
        dedupe_s: float = 2.0, from_event: bool = False, direct: bool = False,
        label_en: str | None = None, detail_en: str | None = None,
    ) -> None:
        now = time.time() if now is None else now
        if not from_event and key in self._latched:
            return
        last = self._dedupe.get(key)
        if last is not None and now - last < dedupe_s - 1e-6:
            return
        self._dedupe[key] = now
        if not from_event:
            self._latched.add(key)
        # Keep dedupe bounded over long sessions.
        if len(self._dedupe) > 400:
            cutoff = now - 600
            self._dedupe = {k: v for k, v in self._dedupe.items() if v >= cutoff}
        trigger = {
            "id": uuid.uuid4().hex[:12],
            "t": now,
            "key": key,
            "priority": priority,
            "label": label,
            "detail": detail,
            "code": code,
            "tone": tone,
            "data": data or {},
            "direct": bool(direct),
        }
        if label_en is not None:
            trigger["label_en"] = label_en
        if detail_en is not None:
            trigger["detail_en"] = detail_en
        self._triggers.append(trigger)

    def poll_triggers(self, now: float | None = None) -> list[dict[str, Any]]:
        now = time.time() if now is None else float(now)
        with self._lock:
            if not self._raw:
                return []
            if now - self._last_trigger_poll >= 0.4:
                self._last_trigger_poll = now
                self._evaluate_periodic(now)
            result = list(self._triggers)
            self._triggers.clear()
            return result

    def _immediate_periodic(self, pid: int, data: dict[str, Any], now: float) -> None:
        """Latency-sensitive transition checks on arrival of particular packet types."""
        idx = self.player_index
        mode = self._session_mode()
        if pid == 2:
            rows = [_d(r) for r in _l(data.get("lap_data"))]
            if idx >= len(rows):
                return
            row = rows[idx]
            prev = self._prev
            old_pit = prev.get("pit_status")
            new_pit = _i(row.get("m_pitStatus"), 0)
            if old_pit is not None and new_pit != old_pit and mode == "race":
                if new_pit == 1:
                    self._emit_trigger("pit_enter", "high", "车手进入维修区", "已进入进站通道，确认限速器、轮胎与停站时间；关注出站交通。", code="PIT", tone="warn", now=now, dedupe_s=8)
                    self._latched.discard("pit_exit")
                elif old_pit == 0 and new_pit == 0:
                    pass
                if old_pit in (1, 2) and new_pit == 0:
                    stop_ms = _i(row.get("m_pitStopTimerInMS"), 0)
                    lane_ms = _i(row.get("m_pitLaneTimeInLaneInMS"), 0)
                    detail = "已完成停站回到赛道"
                    if stop_ms > 0:
                        detail += f"，最近停站 {stop_ms / 1000:.1f} 秒"
                    self._emit_trigger("pit_exit", "high", "出站 · 回到赛道", detail + "。重新评估轮胎升温、交通和下一个策略窗口。", code="PIT", tone="good", now=now, dedupe_s=8)
                    self._latched.discard("pit_enter")
            prev["pit_status"] = new_pit
            penalty = _i(row.get("m_penalties"), 0)
            old_pen = prev.get("penalties")
            if old_pen is not None and penalty > old_pen:
                self._emit_trigger(
                    "penalty_time_change", "high", "罚时/处罚变化",
                    (f"当前累计时间罚时 {penalty} 秒，确认是否需在停站中执行。"
                     if mode == "race" else f"当前累计罚时/罚退 {penalty}，确认对本次排位/练习成绩或发车格的影响，避免继续触发赛道限制处罚。"),
                    code="PENA", tone="danger", now=now, dedupe_s=5,
                )
            prev["penalties"] = penalty
            unserved = _i(row.get("m_numUnservedDriveThroughPens"), 0) + _i(row.get("m_numUnservedStopGoPens"), 0)
            old_unserved = prev.get("unserved")
            if old_unserved is not None and unserved > old_unserved and mode == "race":
                self._emit_trigger("penalty_unserved", "critical", "有尚未执行的罚时", "必须安排进站执行罚时，否则可能被取消资格；提醒车手并调整停站计划。", code="PENA", tone="danger", now=now, dedupe_s=8)
            prev["unserved"] = unserved
            warnings = _i(row.get("m_totalWarnings"), 0)
            old_warn = prev.get("warnings")
            if old_warn is not None and warnings > old_warn:
                self._emit_trigger("warnings_change", "medium", "收到赛会警告", f"累计警告增至 {warnings} 次，留意切弯与赛道边界。", code="WARN", tone="warn", now=now, dedupe_s=5)
            prev["warnings"] = warnings
            new_driver_status = _i(row.get("m_driverStatus"), 0)
            old_driver_status = prev.get("driver_status")
            if old_driver_status is not None and new_driver_status != old_driver_status and mode in {"qualifying", "time_trial"}:
                if new_driver_status == 3:
                    self._emit_trigger(
                        f"quali_out_lap_{_i(self._packet_data(1).get('m_sessionType'), -1)}_{_i(row.get('m_currentLapNum'), 0)}",
                        "medium", "排位赛出场圈 · 准备飞驰圈",
                        "现在进入出场圈/准备圈，不是飞驰圈。只给一句针对当前预热进度、轮胎/刹车状态或赛道交通窗口的专业提醒；"
                        "不要解释基础常识，不谈正赛进站/省油/保胎/名次损失，也不要主动提出站交通。",
                        code="QUALI", tone="info", now=now, dedupe_s=5.0,
                        data={"phase": "out_lap", "lap": _i(row.get("m_currentLapNum"), 0)},
                    )
            prev["driver_status"] = new_driver_status
            if mode in {"qualifying", "time_trial"}:
                self._observe_qualifying_live(row, new_driver_status, now)
            if mode == "qualifying":
                self._track_qualifying_positions(rows, now)
        elif pid == 7:
            rows = self._cars_container(7, "car_status")
            if idx < len(rows):
                prev = self._prev
                unserved_mode = _i(rows[idx].get("m_pitLimiterStatus"), 0)
                prev["pit_limiter"] = unserved_mode
        elif pid == 1:
            # Latch current SC state when an Event packet already announced it,
            # avoiding a duplicate periodic callout.
            sc = _i(data.get("m_safetyCarStatus"), 0)
            self._prev.setdefault("safety_car_status", sc)
            self._prev["weather"] = data.get("m_weather")
            self._prev["track_temp"] = data.get("m_trackTemperature")

    def _evaluate_periodic(self, now: float) -> None:
        idx = self.player_index
        session = self._packet_data(1)
        lap_rows = self._cars_container(2, "lap_data")
        tel_rows = self._cars_container(6, "car_telemetry")
        status_rows = self._cars_container(7, "car_status")
        damage_rows = self._cars_container(10, "car_damage")

        # Once the essential live stream is present, greet the player once.
        if not self._session_ready_emitted and session and lap_rows and tel_rows and status_rows:
            self._session_ready_emitted = True
            stitle = SESSION_TYPES.get(_i(session.get("m_sessionType"), -1), "新会话")
            mode = self._session_mode()
            if mode == "race":
                ready_line = "正赛数据已就绪。请用一句话确认工程师在线，并只根据当前正赛阶段给出此刻最值得关注的一点；尚无必要强行给策略。"
            elif mode in {"qualifying", "time_trial"}:
                ready_line = ("排位赛/计时赛数据已就绪。请用一句话确认工程师在线，按当前圈种（出场圈/飞驰圈/回场圈）给此刻最专业的单圈提醒；"
                              "不要套用正赛省油、保胎、进站策略或超车名次，不必讲基础常识，尚无必要强行给建议。")
            else:
                ready_line = ("练习赛数据已就绪。请用一句话确认工程师在线，按当前练习/测试阶段和圈种给此刻最有用的提醒；"
                              "不要套用正赛策略，不要讲常识，不必强行给建议。")
            self._emit_trigger(
                "session_ready", "high", f"遥测已连接 · {stitle}",
                ready_line,
                code="LINK", tone="good", now=now, dedupe_s=5,
            )

        # Safety car state transitions (events may arrive separately).
        if session:
            sc = _i(session.get("m_safetyCarStatus"), 0)
            old_sc = self._prev.get("safety_car_status")
            if old_sc is not None and sc != old_sc:
                if sc in (1, 2, 3):
                    label = SAFETY_CAR_LABELS.get(sc, "安全车")
                    self._emit_trigger(
                        "safety_car", "critical" if sc == 3 else "high", f"{label}出动",
                        "安全车期间进站损失降低，评估进站换胎机会，同时注意限速、编队与重启。",
                        code="SC", tone="warn", now=now, dedupe_s=8,
                    )
                elif old_sc in (1, 2, 3) and sc == 0:
                    self._emit_trigger(
                        "safety_car_end", "high", "安全车返回 · 准备重启",
                        "赛道即将恢复比赛，关注轮胎与刹车温度、间距和重启机会。",
                        code="SC", tone="info", now=now, dedupe_s=8,
                    )
            self._prev["safety_car_status"] = sc

            # Weather transitions and upcoming rain forecast.
            weather = _i(session.get("m_weather"), 0)
            old_weather = self._prev.get("weather")
            if old_weather is not None and weather != old_weather:
                was_dry = old_weather in (0, 1)
                now_wet = weather in (3, 4, 5)
                self._emit_trigger(
                    "weather_change", "high" if (was_dry and now_wet) else "medium",
                    "赛道天气发生变化",
                    f"天气由 {WEATHER_LABELS.get(old_weather, old_weather)} 变为 {WEATHER_LABELS.get(weather, weather)}。评估轮胎选择与换胎时机。",
                    code="WX", tone="warn" if now_wet else "info", now=now, dedupe_s=8,
                )
            self._prev["weather"] = weather
            forecast = self._weather_forecast(session)
            rain_soon = [f for f in forecast if f["rain_pct"] is not None and f["rain_pct"] >= 55 and 0 <= f["in_min"] <= 25]
            if rain_soon and weather in (0, 1, 2):
                nxt = min(rain_soon, key=lambda f: f["in_min"])
                self._emit_trigger(
                    "rain_incoming", "high" if nxt["in_min"] <= 12 else "medium", "降雨可能到来",
                    f"预报约 {nxt['in_min']} 分钟后降雨概率 {nxt['rain_pct']}%；当前赛道仍干，评估预备半雨胎、进站窗口与气温变化。",
                    code="WX", tone="warn", now=now, data={"forecast": nxt}, dedupe_s=90,
                )

        # Tyre wear thresholds on the player's own car.
        if idx < len(damage_rows):
            dmg = damage_rows[idx]
            wear = [_i(x, -1) for x in _l(dmg.get("m_tyresWear"))[:4]]
            wear = [x for x in wear if x >= 0]
            if wear and self._is_race():
                mx = max(wear)
                level = 85 if mx >= 85 else 68 if mx >= 68 else 52 if mx >= 52 else 0
                if level:
                    key = f"tyre_wear_{level}"
                    # Clear lower latch when a pit stop fits a fresh set.
                    for lvl in (52, 68, 85):
                        if lvl < level:
                            self._latched.discard(f"tyre_wear_{lvl}")
                    self._emit_trigger(
                        key, "critical" if level == 85 else "high" if level == 68 else "medium",
                        "轮胎磨损进入关键区间",
                        f"四轮最大磨损 {mx:.0f}%（RL/RR/FL/FR：{'/'.join(str(x) for x in wear)}）。结合胎龄、圈速衰减与进站窗口判断是否进站或管理轮胎。",
                        code="TYRE", tone="danger" if level >= 85 else "warn", now=now,
                        data={"wear_pct": wear}, dedupe_s=10,
                    )
            blisters = [_i(x, 0) for x in _l(dmg.get("m_tyreBlisters"))[:4]]
            if blisters and max(blisters) >= 35:
                self._emit_trigger(
                    "tyre_blister", "high", "轮胎起泡明显",
                    f"四轮起泡最大 {max(blisters)}%，持续高温或重刹可能进一步恶化，建议管理节奏并评估进站。",
                    code="TYRE", tone="warn", now=now, dedupe_s=20,
                )
            # Only driver-relevant external aero/body damage is exposed to the
            # engineer. Power-unit health/wear/fault telemetry is intentionally
            # never read, alerted on, or passed to the AI.
            critical_damage = {
                "front_left_wing": _i(dmg.get("m_frontLeftWingDamage"), 0),
                "front_right_wing": _i(dmg.get("m_frontRightWingDamage"), 0),
                "rear_wing": _i(dmg.get("m_rearWingDamage"), 0),
                "floor": _i(dmg.get("m_floorDamage"), 0),
                "diffuser": _i(dmg.get("m_diffuserDamage"), 0),
                "sidepod": _i(dmg.get("m_sidepodDamage"), 0),
            }
            aero_bad = {k: v for k, v in critical_damage.items() if v >= 35}
            if aero_bad:
                parts_cn = {"front_left_wing": "左前翼", "front_right_wing": "右前翼", "rear_wing": "后翼", "floor": "底板", "diffuser": "扩散器", "sidepod": "侧箱"}
                desc = "、".join(f"{parts_cn[k]} {v}%" for k, v in aero_bad.items())
                self._emit_trigger(
                    "aero_damage_35", "high", "空气动力学部件受损",
                    f"检测到 {desc}。下压力与平衡可能变化，评估进站更换前翼与继续比赛的节奏；不要假设具体圈速损失。",
                    code="DMG", tone="warn", now=now, dedupe_s=20,
                )

        # Fuel risk and ERS status from the player's own Car Status.
        if idx < len(status_rows) and self._is_race():
            st = status_rows[idx]
            lap = _d(lap_rows[idx]) if idx < len(lap_rows) else {}
            cur_lap = _i(lap.get("m_currentLapNum"), 0)
            total_laps = _i(session.get("m_totalLaps"), 0)
            # Race-mode MFD value is laps of surplus AFTER all scheduled laps
            # (negative = deficit). Do NOT subtract laps_left again.
            fuel_surplus = _f(st.get("m_fuelRemainingLaps"))
            fuel_kg = _f(st.get("m_fuelInTank"))
            if total_laps > 0 and cur_lap > 0 and fuel_surplus is not None and -200 <= fuel_surplus <= 200:
                laps_left = max(1, total_laps - cur_lap + 1)
                margin = fuel_surplus
                level = None
                if margin < -0.3:
                    level = "critical"
                elif margin < 0.4:
                    level = "high"
                elif margin < 1.2:
                    level = "medium"
                if level:
                    key = f"fuel_margin_{level}"
                    for lvl in ("medium", "high", "critical"):
                        if lvl != level:
                            self._latched.discard(f"fuel_margin_{lvl}")
                    self._emit_trigger(
                        key, level, "燃油余量需要管理",
                        f"油箱约 {fuel_kg:.1f} kg，比赛 MFD 显示完赛后燃油富余 {fuel_surplus:+.1f} 圈（正值是跑完全程后多出的余量，负值是缺口；不是当前剩余可跑总圈数；距完赛约 {laps_left} 圈）。"
                        "只有富余偏低/为负才需要管理：直接围绕节省燃油、调整驾驶节奏/混合比/ERS 或收紧完赛目标；暂不需要常规保油。MFD 是估算值，规则只作内部筛选，不要向车手复述。",
                        code="FUEL", tone="danger" if level == "critical" else "warn", now=now,
                        data={"fuel_kg": fuel_kg, "fuel_surplus_laps": fuel_surplus, "laps_left": laps_left, "fuel_data_basis": "race_surplus_after_finish"},
                        dedupe_s=10,
                    )
            energy = _f(st.get("m_ersStoreEnergy"))
            if energy is not None and energy >= 0:
                pct = max(0.0, min(100.0, energy / 4_000_000.0 * 100.0))
                if pct < 8.0:
                    self._emit_trigger(
                        "ers_low", "medium", "ERS 电量偏低",
                        f"ERS 储能约 {pct:.0f}%（按 4 MJ 估算），评估回收与部署节奏，在直道防御或进攻前保留电量。",
                        code="ERS", tone="info", now=now, dedupe_s=25,
                    )

    def _weather_forecast(self, session: dict[str, Any]) -> list[dict[str, Any]]:
        raw = _l(session.get("weather_forecast") or session.get("m_weatherForecastSamples") or session.get("forecasts"))
        if not raw:
            return []
        out: list[dict[str, Any]] = []
        for sample in raw[:64]:
            s = _d(sample)
            offset = _f(s.get("m_timeOffset"), None)
            rain = _f(s.get("m_rainPercentage"), None)
            w = s.get("m_weather")
            out.append({
                "in_min": int(offset) if offset is not None else 0,
                "session_type": s.get("m_sessionType"),
                "weather": WEATHER_LABELS.get(_i(w, -1), "未知"),
                "rain_pct": round(rain, 1) if rain is not None else None,
                "track_temp_c": s.get("m_trackTemperature"),
                "air_temp_c": s.get("m_airTemperature"),
            })
        out.sort(key=lambda x: x["in_min"])
        return out

    # ------------------------------------------------------------- normalized
    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else float(now)
        with self._lock:
            return copy.deepcopy(self._snapshot_unlocked(now))

    def _snapshot_unlocked(self, now: float) -> dict[str, Any]:
        idx = max(0, min(CAR_COUNT - 1, self.player_index))
        session = self._packet_data(1)
        participants = self._cars_container(4, "participants")
        lap_rows = self._cars_container(2, "lap_data")
        setups = self._cars_container(5, "car_setups")
        tel_rows = self._cars_container(6, "car_telemetry")
        status_rows = self._cars_container(7, "car_status")
        damage_rows = self._cars_container(10, "car_damage")

        session_type_id = _i(session.get("m_sessionType"), -1)
        session_type = SESSION_TYPES.get(session_type_id, "等待遥测" if not session else f"会话类型 #{session_type_id}")
        session_mode = session_mode_from_label(session_type)
        total_laps = _i(session.get("m_totalLaps"), 0)
        num_active = _i(_d(self._packet_data(4)).get("m_numActiveCars"), 0)
        if num_active <= 0:
            num_active = sum(1 for p in participants if _i(_d(p).get("m_aiControlled"), 1) == 0) or 0
        forecast = self._weather_forecast(session)
        next_rain = next((f for f in forecast if f["in_min"] >= 0), None)

        def player_part() -> dict[str, Any]:
            return _d(participants[idx]) if idx < len(participants) else {}

        def row(rows: list[dict[str, Any]], i: int) -> dict[str, Any]:
            return rows[i] if i < len(rows) else {}

        pp = player_part()
        pl = row(lap_rows, idx)
        pt = row(tel_rows, idx)
        ps = row(status_rows, idx)
        pd = row(damage_rows, idx)
        psetup = row(setups, idx)

        best_ms = self._observed_best_lap.get(idx)
        last_ms = _i(pl.get("m_lastLapTimeInMS"), 0)
        cur_ms = _i(pl.get("m_currentLapTimeInMS"), 0)
        hist = self._history.get(idx, {})
        hist_best = None
        hist_laps = self._history_laps(hist)
        for lap in hist_laps:
            if lap.get("valid") and lap.get("time_ms", 0) > 0:
                hist_best = lap["time_ms"] if hist_best is None else min(hist_best, lap["time_ms"])
        if hist_best and (best_ms is None or hist_best < best_ms):
            best_ms = hist_best
        sectors = {
            "s1": _parts_time_s(pl.get("m_sector1TimeMSPart"), pl.get("m_sector1TimeMinutesPart")),
            "s2": _parts_time_s(pl.get("m_sector2TimeMSPart"), pl.get("m_sector2TimeMinutesPart")),
            "s3": None,
        }
        # Gap parts may exist in newer helper names; tolerate both layouts.
        gap_ahead = self._gap_from_parts(pl, "m_deltaToCarInFront")
        gap_leader = self._gap_from_parts(pl, "m_deltaToRaceLeader")
        driver_status_id = _i(pl.get("m_driverStatus"), 0)
        lap_phase = LAP_PHASE_BY_DRIVER_STATUS.get(driver_status_id, "on_track")
        wear = [_i(x, 0) for x in _l(pd.get("m_tyresWear"))[:4]] or []
        tyre_temp = [_i(x, 0) for x in _l(pt.get("m_tyresSurfaceTemperature"))[:4]] or []
        tyre_inner = [_i(x, 0) for x in _l(pt.get("m_tyresInnerTemperature"))[:4]] or []
        tyre_pressure = [_f(x, 0.0) or 0.0 for x in _l(pt.get("m_tyresPressure"))[:4]] or []
        tyre_damage = [_i(x, 0) for x in _l(pd.get("m_tyresDamage"))[:4]] or []
        brakes_temp = [_i(x, 0) for x in _l(pt.get("m_brakesTemperature"))[:4]] or []
        brakes_damage = [_i(x, 0) for x in _l(pd.get("m_brakesDamage"))[:4]] or []
        blisters = [_i(x, 0) for x in _l(pd.get("m_tyreBlisters"))[:4]] or []
        surface_types = [_i(x, 0) for x in _l(pt.get("m_surfaceType"))[:4]] or []
        compound_actual = _i(ps.get("m_actualTyreCompound"), -1)
        compound_visual = _i(ps.get("m_visualTyreCompound"), -1)
        tyre_name = compound_label(compound_actual, compound_visual) if ps else "—"
        fuel_raw_laps = _f(ps.get("m_fuelRemainingLaps"))
        if fuel_raw_laps is not None and not math.isfinite(float(fuel_raw_laps)):
            fuel_raw_laps = None
        # F1 25 MFD semantics differ by session type:
        # - Race/Sprint: m_fuelRemainingLaps is the fuel delta / laps of fuel
        #   surplus AFTER completing the full race distance (may be negative
        #   when short). It is NOT total laps remaining; never subtract laps_left.
        # - Qualifying/Practice/Time Trial: it is the number of laps the
        #   remaining fuel can still run.
        fuel_laps_remaining: float | None = None
        fuel_surplus_laps: float | None = None
        fuel_laps_available: float | None = None
        if session_mode == "race":
            if fuel_raw_laps is not None and -200.0 <= fuel_raw_laps <= 200.0:
                fuel_surplus_laps = round(float(fuel_raw_laps), 2)
                current_lap_no = _i(pl.get("m_currentLapNum"), 0)
                if total_laps > 0 and current_lap_no > 0:
                    laps_left_for_fuel = max(1, total_laps - current_lap_no + 1)
                    fuel_laps_available = round(max(0.0, laps_left_for_fuel + fuel_surplus_laps), 2)
            fuel_data_basis = "race_surplus_after_finish" if fuel_surplus_laps is not None else "unavailable"
        else:
            if fuel_raw_laps is not None and 0.0 < fuel_raw_laps < 500.0:
                fuel_laps_remaining = round(float(fuel_raw_laps), 2)
                fuel_laps_available = fuel_laps_remaining
            fuel_data_basis = "remaining_laps_of_fuel" if fuel_laps_remaining is not None else "unavailable"
        fuel_kg = _f(ps.get("m_fuelInTank"))
        fuel_capacity = _f(ps.get("m_fuelCapacity"))
        ers_energy = _f(ps.get("m_ersStoreEnergy"))
        ers_pct = None
        if ps and ers_energy is not None and ers_energy >= 0 and self._players_own_visible():
            ers_pct = round(max(0.0, min(100.0, ers_energy / 4_000_000.0 * 100.0)), 1)
        # Damage summary: max structural damage percentage.
        structural_damage = {
            "front_left_wing_pct": _i(pd.get("m_frontLeftWingDamage"), 0),
            "front_right_wing_pct": _i(pd.get("m_frontRightWingDamage"), 0),
            "rear_wing_pct": _i(pd.get("m_rearWingDamage"), 0),
            "floor_pct": _i(pd.get("m_floorDamage"), 0),
            "diffuser_pct": _i(pd.get("m_diffuserDamage"), 0),
            "sidepod_pct": _i(pd.get("m_sidepodDamage"), 0),
        }
        damage_pct = max([v for k, v in structural_damage.items() if k.endswith("_pct") and isinstance(v, int)] or [0])
        fia_flag = _i(ps.get("m_vehicleFiaFlags"), 0)
        # If the car flag is unavailable, surface the most severe marshalling flag.
        if fia_flag <= 0 and session:
            zones = _l(session.get("marshal_zones") or session.get("m_marshalZones"))
            zone_flags = []
            for z in zones[:21]:
                zd = _d(z)
                f = zd.get("m_zoneFlag", zd.get("flag", -1))
                if isinstance(f, int) and f > 0:
                    zone_flags.append(f)
            if zone_flags:
                fia_flag = 3 if 3 in zone_flags else 2 if 2 in zone_flags else 1
        weather_id = _i(session.get("m_weather"), 0)
        position = _i(pl.get("m_carPosition"), 0)
        name = _sanitize_name(pp.get("m_name")) if pp else "等待车手"
        team = _team_label(pp.get("m_teamId"), pp.get("m_myTeam")) if pp else "—"
        # Car list: include active participants, classified by laps/position.
        cars: list[dict[str, Any]] = []
        limit = min(max(num_active or len(participants), 0), max(len(participants), len(lap_rows), len(tel_rows)))
        for i in range(limit):
            part = row(participants, i)
            lp = row(lap_rows, i)
            tp = row(tel_rows, i)
            stp = row(status_rows, i)
            if not part and not lp and not tp:
                continue
            cs = _sanitize_name(part.get("m_name")) if part else f"车手#{i}"
            cars.append({
                "index": i,
                "name": cs,
                "is_ai": bool(_i(part.get("m_aiControlled"), 1)) if part else None,
                "is_player": i == idx,
                "team": _team_label(part.get("m_teamId"), part.get("m_myTeam")) if part else "未知车队",
                "car_number": _i(part.get("m_raceNumber"), 0) if part else None,
                "position": _i(lp.get("m_carPosition"), 0),
                "lap": _i(lp.get("m_currentLapNum"), 0),
                "gap_ahead_s": self._gap_from_parts(lp, "m_deltaToCarInFront"),
                "gap_leader_s": self._gap_from_parts(lp, "m_deltaToRaceLeader"),
                "last_lap_s": (lambda x: x / 1000.0 if x and x > 0 else None)(_i(lp.get("m_lastLapTimeInMS"), 0)),
                "best_lap_s": (lambda x: x / 1000.0 if x and x > 0 else None)(max(self._observed_best_lap.get(i, 0), 0)),
                "current_lap_s": (lambda x: x / 1000.0 if x and x > 0 else None)(_i(lp.get("m_currentLapTimeInMS"), 0)),
                "pit_status": _i(lp.get("m_pitStatus"), 0),
                "num_pit_stops": _i(lp.get("m_numPitStops"), 0),
                "grid_position": _i(lp.get("m_gridPosition"), 0),
                "penalties_s": _i(lp.get("m_penalties"), 0),
                "warnings": _i(lp.get("m_totalWarnings"), 0),
                "unserved_penalties": _i(lp.get("m_numUnservedDriveThroughPens"), 0) + _i(lp.get("m_numUnservedStopGoPens"), 0),
                "result_status": RESULT_STATUS_LABELS.get(_i(lp.get("m_resultStatus"), 0), "未知"),
                "tyre": compound_label(stp.get("m_actualTyreCompound"), stp.get("m_visualTyreCompound")) if stp else "未知",
                "tyre_age_laps": _i(stp.get("m_tyresAgeLaps"), 0) if stp else None,
                "speed_kph": _i(tp.get("m_speed"), 0) if tp else None,
                "current_lap_invalid": bool(_i(lp.get("m_currentLapInvalid"), 0)),
            })
        cars.sort(key=lambda c: (c["position"] if c["position"] > 0 else 999, c["index"]))
        # Immediate neighbour behind gives useful undercut/defence context.
        ordered = [c for c in cars if c["position"] > 0]
        gap_behind = None
        for j, c in enumerate(ordered):
            if c["index"] == idx and j + 1 < len(ordered):
                gap_behind = ordered[j + 1].get("gap_ahead_s")
                break
        # Pit window and session info.
        pit_ideal = _i(session.get("m_pitStopWindowIdealLap"), 0) or None
        pit_latest = _i(session.get("m_pitStopWindowLatestLap"), 0) or None
        pit_rejoin = _i(session.get("m_pitStopRejoinPosition"), 0) or None
        forecast_min = next((f for f in forecast if f["in_min"] >= 0), None)
        rain_pct = next_rain["rain_pct"] if next_rain else None
        under_live = self._last_packet_at is not None
        data_age = max(0.0, now - self._last_packet_at) if self._last_packet_at is not None else None
        stale = data_age is None or data_age > 4.0

        # History-derived recent laps/stints (bounded).
        recent_laps = hist_laps[-6:]
        history_summary = {
            "num_laps": _i(hist.get("m_numLaps"), 0) if hist else None,
            "num_tyre_stints": _i(hist.get("m_numTyreStints"), 0) if hist else None,
            "best_lap_s": hist_best / 1000.0 if hist_best else None,
            "recent_laps": recent_laps[-5:],
            "latest_stint": self._latest_stint(hist),
        }
        tyre_sets_summary = self._available_tyre_sets(idx)
        setup = self._setup_summary(psetup)
        snapshot = {
            "packet_version": 2025,
            "session_uid": self.session_uid,
            "received_at": self._last_packet_at,
            "data_age_s": round(data_age, 3) if data_age is not None else None,
            "live": under_live,
            "stale": stale,
            "packets_seen": sorted(self._packet_counts),
            "player_index": idx,
            "session": {
                "type_id": session_type_id,
                "type": session_type,
                "mode": session_mode,
                "mode_label": MODE_LABELS.get(session_mode, "未知会话"),
                "weather_id": weather_id,
                "weather": WEATHER_LABELS.get(weather_id, "未知"),
                "track_temp_c": session.get("m_trackTemperature"),
                "air_temp_c": session.get("m_airTemperature"),
                "total_laps": total_laps,
                "track_id": session.get("m_trackId"),
                "track_length_m": _i(session.get("m_trackLength"), 0) or None,
                "session_time_left_s": _i(session.get("m_sessionTimeLeft"), 0) or None,
                "session_duration_s": _i(session.get("m_sessionDuration"), 0) or None,
                "pit_speed_limit_kph": _i(session.get("m_pitSpeedLimit"), 0) or None,
                "safety_car_status": _i(session.get("m_safetyCarStatus"), 0),
                "safety_car": SAFETY_CAR_LABELS.get(_i(session.get("m_safetyCarStatus"), 0), "未知") if session else "无数据",
                "num_safety_car_periods": _i(session.get("m_numSafetyCarPeriods"), 0),
                "num_vsc_periods": _i(session.get("m_numVirtualSafetyCarPeriods"), 0),
                "num_red_flag_periods": _i(session.get("m_numRedFlagPeriods"), 0),
                "game_paused": bool(_i(session.get("m_gamePaused"), 0)),
                "is_spectating": bool(_i(session.get("m_isSpectating"), 0)),
                "network_game": bool(_i(session.get("m_networkGame"), 0)),
                "ai_difficulty": _i(session.get("m_aiDifficulty"), 0) if session else None,
                "forecast_accuracy": "完美" if _i(session.get("m_forecastAccuracy"), 0) == 0 else "近似" if session else "—",
                "forecast": forecast[:8],
                "rain_pct": rain_pct,
                "time_of_day_min": session.get("m_timeOfDay"),
            },
            "player": {
                "index": idx,
                "name": name,
                "team": team,
                "car_number": _i(pp.get("m_raceNumber"), 0) or None,
                "is_ai": bool(_i(pp.get("m_aiControlled"), 0)),
                "position": position,
                "grid_position": _i(pl.get("m_gridPosition"), 0) or None,
                "total_cars": num_active,
                "lap": _i(pl.get("m_currentLapNum"), 0),
                "total_laps": total_laps,
                "gap_ahead_s": gap_ahead,
                "gap_behind_s": gap_behind,
                "gap_leader_s": gap_leader,
                "last_lap_s": last_ms / 1000.0 if last_ms > 0 else None,
                "current_lap_s": cur_ms / 1000.0 if cur_ms > 0 else None,
                "best_lap_s": best_ms / 1000.0 if best_ms and best_ms > 0 else None,
                "sectors_s": sectors,
                "pit_status_id": _i(pl.get("m_pitStatus"), 0),
                "pit_status": PIT_STATUS_LABELS.get(_i(pl.get("m_pitStatus"), 0), "未知"),
                "num_pit_stops": _i(pl.get("m_numPitStops"), 0),
                "pit_stop_timer_s": (_i(pl.get("m_pitStopTimerInMS"), 0) / 1000.0) if _i(pl.get("m_pitStopTimerInMS"), 0) > 0 else None,
                "pit_lane_timer_s": (_i(pl.get("m_pitLaneTimeInLaneInMS"), 0) / 1000.0) if _i(pl.get("m_pitLaneTimeInLaneInMS"), 0) > 0 else None,
                "penalties_s": _i(pl.get("m_penalties"), 0),
                "warnings": _i(pl.get("m_totalWarnings"), 0),
                "unserved_penalties": _i(pl.get("m_numUnservedDriveThroughPens"), 0) + _i(pl.get("m_numUnservedStopGoPens"), 0),
                "current_lap_invalid": bool(_i(pl.get("m_currentLapInvalid"), 0)),
                "driver_status_id": driver_status_id,
                "driver_status": DRIVER_STATUS_LABELS.get(driver_status_id, "未知"),
                "lap_phase": lap_phase,
                "lap_phase_label": LAP_PHASE_LABELS.get(lap_phase, "未知"),
                "lap_purpose": LAP_PURPOSE_LABELS.get(lap_phase, "未知圈种"),
                "lap_is_flying": bool(lap_phase == "flying_lap" and session_mode in {"qualifying", "time_trial", "race"}),
                "speed_kph": _i(pt.get("m_speed"), 0),
                "gear": _i(pt.get("m_gear"), 0),
                "rpm": _i(pt.get("m_engineRPM"), 0),
                "throttle": round(max(0.0, min(1.0, _f(pt.get("m_throttle"), 0.0) or 0.0)), 3),
                "brake": round(max(0.0, min(1.0, _f(pt.get("m_brake"), 0.0) or 0.0)), 3),
                "steer": round(max(-1.0, min(1.0, _f(pt.get("m_steer"), 0.0) or 0.0)), 3),
                "clutch": _i(pt.get("m_clutch"), 0),
                "drs": bool(_i(pt.get("m_drs"), 0)),
                "rev_lights_pct": _i(pt.get("m_revLightsPercent"), 0),
                "suggested_gear": _i(pt.get("m_suggestedGear"), 0),
                "pit_limiter": bool(_i(ps.get("m_pitLimiterStatus"), 0)),
                "drs_allowed": bool(_i(ps.get("m_drsAllowed"), 0)),
                "drs_activation_distance_m": _i(ps.get("m_drsActivationDistance"), 0),
                "tyre": tyre_name,
                "tyre_actual_id": compound_actual,
                "tyre_visual_id": compound_visual,
                "tyre_age_laps": _i(ps.get("m_tyresAgeLaps"), 0) if ps else None,
                "fuel_kg": round(fuel_kg, 2) if fuel_kg is not None else None,
                "fuel_capacity_kg": round(fuel_capacity, 2) if fuel_capacity is not None else None,
                "fuel_laps_remaining": fuel_laps_remaining,
                "fuel_surplus_laps": fuel_surplus_laps,
                "fuel_laps_available": fuel_laps_available,
                "fuel_data_basis": fuel_data_basis,
                "fuel_mix": FUEL_MIX_LABELS.get(_i(ps.get("m_fuelMix"), -1), "未知") if ps else "未知",
                "ers_pct": ers_pct,
                "ers_mode": ERS_MODE_LABELS.get(_i(ps.get("m_ersDeployMode"), -1), "未知") if ps else "未知",
                "tc": TC_LABELS.get(_i(ps.get("m_tractionControl"), -1), "未知"),
                "abs": bool(_i(ps.get("m_antiLockBrakes"), 0)),
                "front_brake_bias_pct": _i(ps.get("m_frontBrakeBias"), 0) if ps else None,
                "fia_flag_id": fia_flag,
                "flags": FLAG_LABELS.get(fia_flag, FLAG_LABELS[0]),
                "position": position,
                "speed_kph_ui": _i(pt.get("m_speed"), 0),
                "throttle_ui": round(max(0.0, min(1.0, _f(pt.get("m_throttle"), 0.0) or 0.0)), 3),
                "brake_ui": round(max(0.0, min(1.0, _f(pt.get("m_brake"), 0.0) or 0.0)), 3),
                "steer_ui": round(max(-1.0, min(1.0, _f(pt.get("m_steer"), 0.0) or 0.0)), 3),
                "tyres": {
                    "wear_pct": wear,
                    "surface_temp_c": tyre_temp,
                    "inner_temp_c": tyre_inner,
                    "pressure_psi": [round(x, 2) for x in tyre_pressure],
                    "damage_pct": tyre_damage,
                    "blister_pct": blisters,
                    "brake_temp_c": brakes_temp,
                    "brake_damage_pct": brakes_damage,
                    "surface_type": surface_types,
                },
                "tyres_max_wear_pct": max(wear) if wear else None,
                "tyres_avg_surface_temp_c": round(sum(tyre_temp) / len(tyre_temp), 1) if tyre_temp else None,
                "damage": structural_damage,
                "damage_pct": damage_pct,
                "setup": setup,
                "history": history_summary,
                "tyre_sets": tyre_sets_summary,
                "motion_ex_summary": self._motion_summary(),
            },
            "cars": cars,
            "history": history_summary,
            "tyre_sets": tyre_sets_summary,
            "setup": setup,
            "pit_window": {"ideal_lap": pit_ideal, "latest_lap": pit_latest, "rejoin_position": pit_rejoin},
        }
        snap_player = snapshot["player"]
        # Flat UI mirrors (also kept separately inside player for AI).
        snapshot["telemetry"] = {
            "speed_kph": snap_player["speed_kph"], "gear": snap_player["gear"], "rpm": snap_player["rpm"],
            "throttle": snap_player["throttle"], "brake": snap_player["brake"], "steer": snap_player["steer"],
            "drs": snap_player["drs"], "position": position, "total_cars": num_active,
            "lap": snap_player["lap"], "total_laps": total_laps,
            "last_lap_s": snap_player["last_lap_s"], "current_lap_s": snap_player["current_lap_s"], "best_lap_s": snap_player["best_lap_s"],
            "sectors": sectors, "gap_ahead_s": gap_ahead, "gap_behind_s": gap_behind, "gap_leader_s": gap_leader,
            "fuel_kg": snap_player["fuel_kg"], "fuel_laps": snap_player["fuel_laps_available"], "fuel_capacity_kg": snap_player["fuel_capacity_kg"],
            "fuel_laps_remaining": snap_player["fuel_laps_remaining"], "fuel_surplus_laps": snap_player["fuel_surplus_laps"],
            "fuel_laps_available": snap_player["fuel_laps_available"], "fuel_data_basis": snap_player["fuel_data_basis"],
            "ers_pct": ers_pct, "ers_mode": snap_player["ers_mode"], "tyre": tyre_name, "tyre_age": snap_player["tyre_age_laps"],
            "tyre_wear_pct": snap_player["tyres_max_wear_pct"],
            "tyre_temp_c": snap_player["tyres_avg_surface_temp_c"], "tyre_pressure_psi": round(sum(tyre_pressure) / len(tyre_pressure), 2) if tyre_pressure else None,
            "track_temp_c": session.get("m_trackTemperature"), "air_temp_c": session.get("m_airTemperature"),
            "weather": snapshot["session"]["weather"], "rain_pct": rain_pct, "flags": snap_player["flags"],
            "pit": bool(snap_player["pit_status_id"]), "pit_status": snap_player["pit_status_id"],
            "penalties_s": snap_player["penalties_s"], "warnings": snap_player["warnings"],
            "damage_pct": damage_pct,
            "position": position, "total_cars": num_active,
            "player": {"name": name, "team": team, "car_number": snap_player["car_number"]},
            "session_type": session_type,
            "session_mode": session_mode,
            "driver_status_id": driver_status_id,
            "driver_status": snap_player["driver_status"],
            "lap_phase": lap_phase,
            "lap_phase_label": snap_player["lap_phase_label"],
            "lap_purpose": snap_player["lap_purpose"],
            "tyre_actual_id": compound_actual, "tyre_visual_id": compound_visual,
            "tyre_age_laps": snap_player["tyre_age_laps"],
            "front_brake_bias_pct": snap_player["front_brake_bias_pct"],
            "gear_suggested": snap_player["suggested_gear"],
        }
        return snapshot

    def _players_own_visible(self) -> bool:
        return True  # own car telemetry is always available per F1 25 spec

    @staticmethod
    def _gap_from_parts(row: dict[str, Any], prefix: str) -> float | None:
        if not row:
            return None
        # Prefer direct float fields if a parser exposes them.
        for direct in (f"{prefix}S", f"{prefix}_s", prefix):
            v = _f(row.get(direct))
            if v is not None:
                return round(v, 3)
        ms = row.get(f"{prefix}MSPart")
        mins = row.get(f"{prefix}MinutesPart")
        if ms is None and mins is None:
            return None
        total = _i(ms, 0) + _i(mins, 0) * 60000
        return round(total / 1000.0, 3) if total >= 0 else None

    def _history_laps(self, hist: dict[str, Any]) -> list[dict[str, Any]]:
        raw_laps = _l(hist.get("lap_times"))
        count = _i(hist.get("m_numLaps"), len(raw_laps))
        out: list[dict[str, Any]] = []
        for i, item in enumerate(raw_laps[: min(count, 100)]):
            d = _d(item)
            ms = _i(d.get("time_ms", d.get("m_lapTimeInMS", d.get("m_lapTime", 0))), 0)
            if ms <= 0:
                continue
            valid = d.get("valid", d.get("is_valid"))
            bits = _i(d.get("m_lapValidBitFlags", 0), 0)
            if valid is None:
                valid = bool(bits & 1) if bits else True
            s1 = _f(d.get("s1_s"))
            if s1 is None:
                a, b = _i(d.get("m_sector1TimeInMS", d.get("sector1_ms", 0)), 0), _i(d.get("m_sector1TimeMinutes", 0), 0)
                s1 = (b * 60000 + a) / 1000.0 if a or b else None
            s2 = _f(d.get("s2_s"))
            if s2 is None:
                a, b = _i(d.get("m_sector2TimeInMS", d.get("sector2_ms", 0)), 0), _i(d.get("m_sector2TimeMinutes", 0), 0)
                s2 = (b * 60000 + a) / 1000.0 if a or b else None
            s3 = _f(d.get("s3_s"))
            if s3 is None:
                a, b = _i(d.get("m_sector3TimeInMS", d.get("sector3_ms", 0)), 0), _i(d.get("m_sector3TimeMinutes", 0), 0)
                s3 = (b * 60000 + a) / 1000.0 if a or b else None
            # Individual sector validity bits if provided; otherwise inherit lap validity.
            out.append({
                "lap": i + 1, "time_ms": ms, "time_s": ms / 1000.0, "valid": bool(valid),
                "s1_s": s1, "s2_s": s2, "s3_s": s3,
                "s1_valid": bool(bits & 0x02) if bits else bool(valid),
                "s2_valid": bool(bits & 0x04) if bits else bool(valid),
                "s3_valid": bool(bits & 0x08) if bits else bool(valid),
            })
        return out

    def _latest_stint(self, hist: dict[str, Any]) -> dict[str, Any] | None:
        raw = _l(hist.get("tyre_stints"))
        if not raw:
            return None
        d = _d(raw[0])
        if not d:
            return None
        end = _i(d.get("m_endLap", d.get("end_lap", 0)), 0)
        return {
            "end_lap": "进行中" if end == 255 else end,
            "compound": compound_label(d.get("m_tyreActualCompound", d.get("actual_compound", 0)), d.get("m_tyreVisualCompound", d.get("visual_compound", 0))),
        }

    def _available_tyre_sets(self, car_idx: int) -> list[dict[str, Any]]:
        ts = self._tyre_sets.get(car_idx)
        if not ts:
            return []
        raw = _l(ts.get("tyre_sets"))
        used: dict[str, int] = {}
        out: list[dict[str, Any]] = []
        for i, item in enumerate(raw[:20]):
            d = _d(item)
            if not d:
                continue
            if _i(d.get("m_available", d.get("available", 0)), 0) != 1:
                continue
            label = compound_label(d.get("m_actualTyreCompound", d.get("actual_compound", 0)), d.get("m_visualTyreCompound", d.get("visual_compound", 0)))
            used[label] = used.get(label, 0) + 1
            if used[label] <= 3:  # AI only needs a compact set inventory
                out.append({
                    "compound": label,
                    "wear_pct": _i(d.get("m_wear", d.get("wear", 0)), 0),
                    "life_span_laps": _i(d.get("m_lifeSpan", d.get("life_span", 0)), 0),
                    "usable_life_laps": _i(d.get("m_usableLife", d.get("usable_life", 0)), 0),
                    "lap_delta_ms": _i(d.get("m_lapDeltaTime", d.get("lap_delta_ms", 0)), 0),
                    "fitted": bool(_i(d.get("m_fitted", 0), 0)),
                })
        return out

    @staticmethod
    def _setup_summary(setup: dict[str, Any]) -> dict[str, Any]:
        if not setup:
            return {}
        keys = (
            "m_frontWing", "m_rearWing", "m_onThrottle", "m_offThrottle", "m_frontCamber", "m_rearCamber",
            "m_frontToe", "m_rearToe", "m_frontSuspension", "m_rearSuspension", "m_frontAntiRollBar",
            "m_rearAntiRollBar", "m_frontSuspensionHeight", "m_rearSuspensionHeight", "m_brakePressure",
            "m_brakeBias", "m_engineBraking", "m_rearLeftTyrePressure", "m_rearRightTyrePressure",
            "m_frontLeftTyrePressure", "m_frontRightTyrePressure", "m_ballast", "m_fuelLoad",
        )
        return {k: setup.get(k) for k in keys if k in setup}

    def _motion_summary(self) -> dict[str, Any]:
        data = self._motion_ex
        if not data:
            return {}
        out: dict[str, Any] = {}
        for key, label in (
            ("m_wheelSlipRatio", "wheel_slip_ratio"), ("m_wheelSlipAngle", "wheel_slip_angle"),
            ("m_wheelVertForce", "wheel_vertical_force"), ("m_chassisYaw", "chassis_yaw_rad"),
            ("m_chassisPitch", "chassis_pitch_rad"), ("m_frontWheelsAngle", "front_wheels_angle_rad"),
            ("m_heightOfCOGAboveGround", "cog_height_m"),
        ):
            if key in data:
                out[label] = data[key]
        return out
