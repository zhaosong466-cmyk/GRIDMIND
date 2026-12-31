"""GRIDMIND 比赛策略 / 赛前会议模块（草稿 → 保存并锁定 → 冲突 → 显式修订）。

产品规则摘要
============
* 一份草稿含 1–4 个计划，按顺序自动命名 ``A/B/C/D``；每个计划 **1–4 次进站**，
  每个 stint 至少 1 圈。``pit_laps=[k1..kn]`` 表示第 k 圈结束后进站：
  ``1 <= k1 < ... < kn <= total_laps-1``，区间 ``[1..k1] [k1+1..k2] ... [kn+1..total]``。
* 五种干/雨胎：SOFT / MEDIUM / HARD / INTERMEDIATE / WET。允许任意混用；本模块
  不附加“干地两配方”等竞赛规则——这里只做结构化赛前规划。
* **草稿永不暴露给 AI**：只有通过校验、原子写入 ``saved`` 并 ``locked=True``
  的计划才是有效策略。草稿只保存于本地状态文件供页面读取。
* 没有有效正赛遥测时可由玩家强制手动设置总圈数（2–999）进入手动来源；手动保存
  后真实遥测到达且圈数不同 → 生成 ``conflict``，**不修改 saved**，只通过
  ``event_sink`` 派发一次 ``conflict_started``。冲突只能由玩家显式请求修订解决。
* 遥测来源的 saved 在同一已绑定场次里总圈数改变，同样按冲突处理。
* 新的有效 live ``session_uid`` 到来：旧场 saved/draft/conflict 留档到
  ``<root>/history/``，不用于新场；新场生成未锁定的遥测草稿。
* 本模块不调用任何模型、不播音频、不处理 AI 指令。``set_active_plan`` 由主 AI
  在通过自己的隐藏控制协议确认后调用。

存储布局::

    <root>/state.json               当前状态（scene / saved / draft / conflict）
    <root>/history/*.json           被修订替换的旧 saved、被新场次替换的旧场状态留档

所有写入使用同目录临时文件 + fsync + ``os.replace`` 原子替换并用线程锁串行化；
损坏的 state.json 会被隔离为 ``state.json.corrupt-*`` 后降级为初始状态。文件内
不保存任何 API Key。
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from aiohttp import web

LOG = logging.getLogger("gridmind.strategy")

SCHEMA_VERSION = 1
PROJECT_ROOT = Path(__file__).resolve().parents[1]
#: 默认存储目录（项目根下 data/strategy）；测试请显式传入 tmp_path。
DEFAULT_STRATEGY_DIR = PROJECT_ROOT / "data" / "strategy"

COMPOUNDS: tuple[str, ...] = ("SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET")
COMPOUND_LABELS: dict[str, str] = {
    "SOFT": "软胎",
    "MEDIUM": "中性胎",
    "HARD": "硬胎",
    "INTERMEDIATE": "半雨胎",
    "WET": "全雨胎",
}
PLAN_IDS: tuple[str, ...] = ("A", "B", "C", "D")
MIN_PLANS = 1
MAX_PLANS = 4
MIN_STOPS = 1
MAX_STOPS = 4
MIN_TOTAL_LAPS = 2
MAX_TOTAL_LAPS = 999
MIN_TOTAL_LAPS_ERROR = "总圈数必须是 2–999 之间的整数"

_SCENE_SOURCES = ("telemetry", "manual", "none")
_DRAFT_SOURCES = ("telemetry", "manual", "revision")
_SAVED_SOURCES = ("telemetry", "manual")
_STRATEGY_ID_RE = re.compile(r"^str_[A-Za-z0-9_]{4,64}$")


class StrategyError(Exception):
    """可安全返回给前端的策略错误（中文消息 + 机器可读 code + HTTP status）。"""

    def __init__(self, message: str, code: str = "invalid", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _clock(now: float | None = None) -> float:
    if now is not None and not isinstance(now, bool) and isinstance(now, (int, float)):
        f = float(now)
        if math.isfinite(f) and f >= 0:
            return round(f, 3)
    return round(time.time(), 3)


def _as_whole_number(value: Any, *, allow_string: bool = False) -> int | None:
    """整数值：接受 int、整数值 float（拒绝 bool/NaN/小数）；可选纯整数字符串。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if allow_string and isinstance(value, str) and re.fullmatch(r"[+-]?\d{1,12}", value.strip()):
        return int(value.strip())
    return None


def _clean_text(value: Any, limit: int = 100) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return None
    s = " ".join(str(value).replace("\x00", "").split())
    if not s:
        return None
    return s[:limit]


def _normalize_uid(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return None
    s = str(value).strip()
    return s[:128] if s else None


def _new_id(prefix: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{stamp}_{uuid.uuid4().hex[:6]}"


def _atomic_json(path: Path, data: Any) -> None:
    """同目录临时文件 → flush/fsync → ``os.replace`` 原子替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        last_exc: OSError | None = None
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                last_exc = None
                break
            except PermissionError as exc:  # 目标短暂被占用时重试
                last_exc = exc
                time.sleep(0.02 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# 校验与默认生成 helper
# ---------------------------------------------------------------------------
def validate_total_laps(value: Any) -> int:
    """总圈数必须是 2–999 的整数（JSON 数字；布尔/字符串/小数/越界一律拒绝）。"""
    total = _as_whole_number(value)
    if total is None:
        raise StrategyError(MIN_TOTAL_LAPS_ERROR, code="invalid_total_laps", status=400)
    if total < MIN_TOTAL_LAPS or total > MAX_TOTAL_LAPS:
        raise StrategyError(f"总圈数必须在 {MIN_TOTAL_LAPS}–{MAX_TOTAL_LAPS} 之间（当前为 {total} 圈）", code="invalid_total_laps", status=400)
    return total


def _pits_are_valid(pit_laps: list[int], total_laps: int) -> bool:
    if not (MIN_STOPS <= len(pit_laps) <= MAX_STOPS):
        return False
    if len(pit_laps) > total_laps - 1:
        return False
    previous = 0
    for lap in pit_laps:
        if lap < 1 or lap > total_laps - 1 or lap <= previous:
            return False
        previous = lap
    return True


def _normalize_compound(value: Any, label: str, position: int) -> str:
    if isinstance(value, str):
        norm = value.strip().upper()
        if norm in COMPOUNDS:
            return norm
    shown = value if isinstance(value, str) else repr(value)
    raise StrategyError(
        f"{label} 第 {position} 段轮胎配方无效：{shown}（仅支持 SOFT、MEDIUM、HARD、INTERMEDIATE、WET）",
        code="invalid_compound", status=400,
    )


def _validate_one_plan(raw: Any, index: int, expected_id: str, total_laps: int, *, strict: bool) -> dict[str, Any]:
    label = f"计划 {expected_id}"
    if not isinstance(raw, dict):
        raise StrategyError(f"第 {index + 1} 个计划格式无效：应为对象", code="invalid_plans", status=400)

    raw_id = raw.get("id")
    if raw_id is not None and not (isinstance(raw_id, str) and not raw_id.strip()):
        if not isinstance(raw_id, str):
            raise StrategyError(f"第 {index + 1} 个计划的编号应为 Plan {expected_id}（计划必须按 A、B、C、D 连续命名）", code="invalid_plan_id", status=400)
        norm_id = raw_id.strip().upper()
        if norm_id.startswith("PLAN "):
            norm_id = norm_id[5:].strip()
        if norm_id != expected_id:
            raise StrategyError(
                f"第 {index + 1} 个计划的编号应为 Plan {expected_id}（计划必须按 A、B、C、D 顺序连续命名，当前为 {raw_id!r}）",
                code="invalid_plan_id", status=400,
            )

    pit_raw = raw.get("pit_laps")
    if not isinstance(pit_raw, (list, tuple)):
        raise StrategyError(f"{label} 的进站圈数（pit_laps）必须是数组", code="invalid_pit_laps", status=400)
    stops = len(pit_raw)
    if stops < MIN_STOPS:
        raise StrategyError(f"{label} 至少有 1 次进站（当前为 {stops} 次）", code="invalid_stops", status=400)
    if stops > MAX_STOPS:
        raise StrategyError(f"{label} 最多允许 {MAX_STOPS} 次进站（当前为 {stops} 次）", code="invalid_stops", status=400)
    if strict and stops > total_laps - 1:
        raise StrategyError(
            f"{label} 安排了 {stops} 次进站，但总圈数只有 {total_laps} 圈：每个 stint 至少 1 圈，最多只能安排 {min(MAX_STOPS, total_laps - 1)} 次进站",
            code="invalid_stops", status=400,
        )

    comp_raw = raw.get("compounds")
    if not isinstance(comp_raw, (list, tuple)):
        raise StrategyError(f"{label} 的轮胎配方（compounds）必须是数组", code="invalid_compounds", status=400)
    if len(comp_raw) != stops + 1:
        raise StrategyError(
            f"{label} 有 {stops} 次进站，应恰好分为 {stops + 1} 个轮胎段（当前为 {len(comp_raw)} 段）",
            code="invalid_compounds", status=400,
        )
    compounds = [_normalize_compound(item, label, pos + 1) for pos, item in enumerate(comp_raw)]

    pits: list[int] = []
    previous: int | None = None
    for offset, raw_lap in enumerate(pit_raw):
        lap = _as_whole_number(raw_lap)
        if lap is None:
            raise StrategyError(
                f"{label} 的第 {offset + 1} 个进站圈数必须是整数（当前值：{raw_lap!r}）",
                code="invalid_pit_lap", status=400,
            )
        if strict:
            if lap < 1 or lap > total_laps - 1:
                raise StrategyError(
                    f"{label} 的第 {offset + 1} 次进站圈数 {lap} 必须在 1–{total_laps - 1} 之间（第 k 圈结束后进站，且前后每个 stint 至少 1 圈）",
                    code="invalid_pit_range", status=400,
                )
            if previous is not None and lap <= previous:
                if lap == previous:
                    reason = f"与第 {offset} 次进站的 {previous} 圈重复"
                else:
                    reason = f"小于第 {offset} 次进站的 {previous} 圈"
                raise StrategyError(
                    f"{label} 的第 {offset + 1} 次进站圈数 {lap} 必须严格大于前一次进站（{reason}；进站边界需严格递增）",
                    code="invalid_pit_order", status=400,
                )
        pits.append(lap)
        previous = lap
    return {"id": expected_id, "compounds": compounds, "pit_laps": pits}


def validate_plans(total_laps: Any, plans: Any) -> list[dict[str, Any]]:
    """严格校验计划列表并返回规范化副本（id/胎种大写、整型圈数）。非法抛 ``StrategyError``。"""
    total = validate_total_laps(total_laps)
    if not isinstance(plans, (list, tuple)):
        raise StrategyError("策略计划必须是数组（1–4 个计划）", code="invalid_plans", status=400)
    count = len(plans)
    if count < MIN_PLANS:
        raise StrategyError(f"至少需要 {MIN_PLANS} 个计划（当前为 {count} 个）", code="invalid_plans", status=400)
    if count > MAX_PLANS:
        raise StrategyError(f"最多只能有 {MAX_PLANS} 个计划（当前为 {count} 个）", code="invalid_plans", status=400)
    return [_validate_one_plan(raw, index, PLAN_IDS[index], total, strict=True) for index, raw in enumerate(plans)]


def _validate_draft_shapes(total_laps: Any, plans: Any) -> list[dict[str, Any]]:
    """草稿/修订的结构校验：数量、编号、轮胎段与整数类型合法；边界值可暂时越界/无序。"""
    total = validate_total_laps(total_laps)
    if not isinstance(plans, (list, tuple)):
        raise StrategyError("策略计划必须是数组（1–4 个计划）", code="invalid_plans", status=400)
    count = len(plans)
    if count < MIN_PLANS:
        raise StrategyError(f"至少需要 {MIN_PLANS} 个计划（当前为 {count} 个）", code="invalid_plans", status=400)
    if count > MAX_PLANS:
        raise StrategyError(f"最多只能有 {MAX_PLANS} 个计划（当前为 {count} 个）", code="invalid_plans", status=400)
    return [_validate_one_plan(raw, index, PLAN_IDS[index], total, strict=False) for index, raw in enumerate(plans)]


def default_pit_laps(total_laps: Any, stops: Any) -> list[int]:
    """生成均匀分布的合法默认进站边界：把总圈数尽量均分为 ``stops+1`` 段。"""
    total = validate_total_laps(total_laps)
    count = _as_whole_number(stops)
    if count is None or count < MIN_STOPS or count > MAX_STOPS:
        raise StrategyError("停站数必须是 1–4 之间的整数", code="invalid_stops", status=400)
    if count > total - 1:
        raise StrategyError(
            f"总圈数 {total} 圈无法安排 {count} 次进站：每个 stint 至少 1 圈，最多只能安排 {min(MAX_STOPS, total - 1)} 次进站",
            code="invalid_stops", status=400,
        )
    base, remainder = divmod(total, count + 1)
    laps = [base + (1 if i < remainder else 0) for i in range(count + 1)]
    boundaries: list[int] = []
    acc = 0
    for length in laps[:-1]:
        acc += length
        boundaries.append(acc)
    return boundaries


def default_plans(total_laps: Any) -> list[dict[str, Any]]:
    """首次设置/遥测草稿的默认模板：Plan A，1 停，SOFT → MEDIUM，边界均匀居中。"""
    total = validate_total_laps(total_laps)
    return [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": default_pit_laps(total, 1)}]


def _fit_compounds(compounds: list[str], length: int) -> list[str]:
    out = list(compounds[:length])
    while len(out) < length:
        out.append(out[-1] if out else "MEDIUM")
    return out


def resize_stops(compounds: Any, pit_laps: Any, new_stops: Any, total_laps: Any) -> dict[str, Any]:
    """把某个计划的停站数调整到 ``new_stops``（1–4），返回合法 ``{"compounds", "pit_laps"}``。

    * 增加停站：在最长 stint 的正中插入新边界（该 stint 拆成两段、沿用同一胎种）；
    * 减少停站：去掉最后一段边界与最后一段轮胎；
    * 当前边界若已不合法（如修订草稿旧边界超出新总圈数）则直接重生为均匀默认；
    * 任何结果都满足：段数 = 停站数 + 1、每段 ≥1 圈、边界严格递增且 ≤ total-1。
    """
    total = validate_total_laps(total_laps)
    wanted = _as_whole_number(new_stops)
    if wanted is None or wanted < MIN_STOPS or wanted > MAX_STOPS:
        raise StrategyError("停站数必须是 1–4 之间的整数", code="invalid_stops", status=400)
    if wanted > total - 1:
        raise StrategyError(
            f"总圈数 {total} 圈无法安排 {wanted} 次进站：每个 stint 至少 1 圈，最多只能安排 {min(MAX_STOPS, total - 1)} 次进站",
            code="invalid_stops", status=400,
        )
    base = _validate_one_plan({"id": "A", "compounds": compounds, "pit_laps": pit_laps}, 0, "A", total, strict=False)
    cur_compounds: list[str] = list(base["compounds"])
    cur_pits: list[int] = list(base["pit_laps"])
    if wanted == len(cur_pits):
        if _pits_are_valid(cur_pits, total):
            return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": cur_pits}
        return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": default_pit_laps(total, wanted)}
    if not _pits_are_valid(cur_pits, total):
        return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": default_pit_laps(total, wanted)}
    if wanted < len(cur_pits):
        return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": cur_pits[:wanted]}
    while len(cur_pits) < wanted:
        bounds = [0] + cur_pits + [total]
        best_index, best_length = 0, -1
        for index in range(len(bounds) - 1):
            length = bounds[index + 1] - bounds[index]
            if length > best_length:
                best_length, best_index = length, index
        if best_length < 2:  # 理论上不会发生（已保证 wanted ≤ total-1），保险重生
            return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": default_pit_laps(total, wanted)}
        insert_lap = bounds[best_index] + best_length // 2
        position = min(best_index, len(cur_pits))
        cur_pits.insert(position, insert_lap)
        donor = cur_compounds[position] if position < len(cur_compounds) else cur_compounds[-1]
        cur_compounds.insert(position + 1, donor)
    return {"compounds": _fit_compounds(cur_compounds, wanted + 1), "pit_laps": cur_pits}


def _fit_plans_to_total(plans: list[dict[str, Any]], total_laps: int) -> list[dict[str, Any]]:
    """遥测草稿在实测总圈数变化时自动修复为合法计划（保留仍合法的计划原样）。"""
    fitted: list[dict[str, Any]] = []
    for index, plan in enumerate(plans[:MAX_PLANS]):
        pid = PLAN_IDS[index]
        raw_pits = plan.get("pit_laps") if isinstance(plan, dict) else None
        raw_compounds = plan.get("compounds") if isinstance(plan, dict) else None
        try:
            checked = _validate_one_plan({"id": pid, "compounds": raw_compounds, "pit_laps": raw_pits}, index, pid, total_laps, strict=True)
            fitted.append(checked)
            continue
        except StrategyError:
            pass
        stops = len(raw_pits) if isinstance(raw_pits, (list, tuple)) else 1
        stops = max(MIN_STOPS, min(MAX_STOPS, stops, total_laps - 1))
        compounds: list[str] = []
        if isinstance(raw_compounds, (list, tuple)):
            for item in raw_compounds:
                norm = item.strip().upper() if isinstance(item, str) else ""
                compounds.append(norm if norm in COMPOUNDS else "MEDIUM")
        if not compounds:
            compounds = ["SOFT", "MEDIUM"]
        fitted.append({"id": pid, "compounds": _fit_compounds(compounds, stops + 1), "pit_laps": default_pit_laps(total_laps, stops)})
    if not fitted:
        fitted = default_plans(total_laps)
    return fitted


# ---------------------------------------------------------------------------
# 状态工具
# ---------------------------------------------------------------------------
def _initial_state() -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "scene": {
            "source": "none",
            "session_uid": None,
            "track_id": None,
            "track_name": None,
            "observed_total_laps": None,
            "manual_total_laps": None,
            "has_live_race": False,
        },
        "saved": None,
        "draft": None,
        "conflict": None,
    }


def _new_draft(source: str, total_laps: int, ts: float, plans: list[dict[str, Any]] | None = None, revision_of: str | None = None) -> dict[str, Any]:
    return {
        "source": source,
        "total_laps": total_laps,
        "plans": copy.deepcopy(plans) if plans is not None else default_plans(total_laps),
        "revision_of": revision_of,
        "updated_at": ts,
    }


def _normalize_live(live: Any) -> dict[str, Any] | None:
    """只有结构完整、圈数有效的正赛 live 才被接受；其余视为无有效遥测。"""
    if not isinstance(live, dict):
        return None
    uid = _normalize_uid(live.get("session_uid"))
    if not uid:
        return None
    total = _as_whole_number(live.get("total_laps"), allow_string=True)
    if total is None or total < MIN_TOTAL_LAPS or total > MAX_TOTAL_LAPS:
        return None
    track_id = _as_whole_number(live.get("track_id"), allow_string=True)
    if track_id is None or track_id < 0:
        track_id = None
    return {
        "session_uid": uid,
        "total_laps": total,
        "track_id": track_id,
        "track_name": _clean_text(live.get("track_name"), 80),
    }


def _normalize_loaded_draft(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    source = raw.get("source")
    if source not in _DRAFT_SOURCES:
        return None
    try:
        total = validate_total_laps(raw.get("total_laps"))
        plans = _validate_draft_shapes(total, raw.get("plans"))
    except StrategyError:
        return None
    revision_of = raw.get("revision_of")
    if source == "revision":
        if not isinstance(revision_of, str) or not _STRATEGY_ID_RE.fullmatch(revision_of):
            return None
    else:
        revision_of = None
    updated = raw.get("updated_at")
    ts = round(float(updated), 3) if isinstance(updated, (int, float)) and not isinstance(updated, bool) and math.isfinite(float(updated)) and updated >= 0 else _clock()
    return {"source": source, "total_laps": total, "plans": plans, "revision_of": revision_of, "updated_at": ts}


def _normalize_loaded_saved(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("locked") is not True:
        return None
    if raw.get("source") not in _SAVED_SOURCES:
        return None
    sid = raw.get("strategy_id")
    if not isinstance(sid, str) or not _STRATEGY_ID_RE.fullmatch(sid):
        return None
    revision = _as_whole_number(raw.get("revision"))
    if revision is None or revision < 1:
        return None
    try:
        total = validate_total_laps(raw.get("total_laps"))
        plans = validate_plans(total, raw.get("plans"))
    except StrategyError:
        return None
    ids = [p["id"] for p in plans]
    active_raw = raw.get("active_plan")
    active = active_raw.strip().upper() if isinstance(active_raw, str) else "A"
    if active not in ids:
        active = "A"
    saved_at = raw.get("saved_at")
    ts = round(float(saved_at), 3) if isinstance(saved_at, (int, float)) and not isinstance(saved_at, bool) and math.isfinite(float(saved_at)) and saved_at >= 0 else _clock()
    return {
        "strategy_id": sid,
        "revision": revision,
        "total_laps": total,
        "source": raw["source"],
        "plans": plans,
        "active_plan": active,
        "saved_at": ts,
        "locked": True,
    }


def _normalize_loaded_conflict(raw: Any, saved: dict[str, Any] | None) -> dict[str, Any] | None:
    if saved is None or not isinstance(raw, dict):
        return None
    cid = raw.get("id")
    uid = _normalize_uid(raw.get("live_session_uid"))
    saved_total = _as_whole_number(raw.get("saved_total_laps"))
    live_total = _as_whole_number(raw.get("live_total_laps"))
    detected = raw.get("detected_at")
    if not (isinstance(cid, str) and re.fullmatch(r"cf_[A-Za-z0-9_]{4,64}", cid) and uid and saved_total is not None and live_total is not None):
        return None
    if saved_total != int(saved["total_laps"]) or live_total == saved_total:
        return None
    if not isinstance(detected, (int, float)) or isinstance(detected, bool) or not math.isfinite(float(detected)) or detected < 0:
        detected = _clock()
    return {
        "id": cid,
        "saved_total_laps": int(saved_total),
        "live_total_laps": int(live_total),
        "live_session_uid": uid,
        "detected_at": round(float(detected), 3),
        "notified": bool(raw.get("notified", True)),
    }


# ---------------------------------------------------------------------------
# StrategyStore
# ---------------------------------------------------------------------------
class StrategyStore:
    """比赛策略状态机 + 原子持久化。所有公开方法线程安全；返回值均为副本。"""

    def __init__(self, root: Path | None = None, event_sink: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self.root = Path(root) if root is not None else DEFAULT_STRATEGY_DIR
        self.state_path = self.root / "state.json"
        self.history_dir = self.root / "history"
        self._event_sink = event_sink if callable(event_sink) else None
        self._lock = threading.RLock()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.history_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            LOG.exception("无法创建比赛策略存储目录：%s", self.root)
        self._state: dict[str, Any] = self._load_state()

    # ------------------------------------------------------------ 持久化
    def _quarantine(self, path: Path) -> None:
        try:
            os.replace(path, path.with_name(path.name + f".corrupt-{uuid.uuid4().hex[:8]}"))
        except OSError:
            LOG.exception("隔离损坏的策略状态文件失败：%s", path)

    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return _initial_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            LOG.warning("strategy state.json 已损坏或无法读取，已隔离并降级为初始状态")
            self._quarantine(self.state_path)
            return _initial_state()
        state = self._normalize_loaded_state(raw)
        if state is None:
            LOG.warning("strategy state.json 内容无效，已隔离并降级为初始状态")
            self._quarantine(self.state_path)
            return _initial_state()
        return state

    @staticmethod
    def _normalize_loaded_state(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict) or raw.get("schema") != SCHEMA_VERSION:
            return None
        state = _initial_state()
        scene_raw = raw.get("scene") if isinstance(raw.get("scene"), dict) else {}
        scene = state["scene"]
        source = scene_raw.get("source")
        scene["source"] = source if source in _SCENE_SOURCES else "none"
        scene["session_uid"] = _normalize_uid(scene_raw.get("session_uid"))
        track_id = _as_whole_number(scene_raw.get("track_id"), allow_string=True)
        scene["track_id"] = track_id if track_id is not None and track_id >= 0 else None
        scene["track_name"] = _clean_text(scene_raw.get("track_name"), 80)
        for key in ("observed_total_laps", "manual_total_laps"):
            value = _as_whole_number(scene_raw.get(key), allow_string=True)
            scene[key] = value if value is not None and MIN_TOTAL_LAPS <= value <= MAX_TOTAL_LAPS else None
        # 启动时尚未观察到 live：不沿用上次进程的在线标志，等 observe_live 刷新。
        scene["has_live_race"] = False

        saved = _normalize_loaded_saved(raw.get("saved"))
        draft = _normalize_loaded_draft(raw.get("draft"))
        if saved is not None:
            if draft is not None and (draft.get("source") != "revision" or draft.get("revision_of") != saved.get("strategy_id")):
                draft = None
        elif draft is not None and draft.get("source") == "revision":
            draft = None
        conflict = _normalize_loaded_conflict(raw.get("conflict"), saved)
        if conflict is not None:
            if conflict["live_total_laps"] != scene.get("observed_total_laps"):
                # 以冲突记录中的实时读数为准（上次进程最后观测值）
                scene["observed_total_laps"] = conflict["live_total_laps"]
            if draft is not None and draft.get("source") == "revision" and draft.get("total_laps") != conflict["live_total_laps"]:
                draft["total_laps"] = conflict["live_total_laps"]
        state["saved"] = saved
        state["draft"] = draft
        state["conflict"] = conflict
        # 没有 saved 却来源为 manual 但无手动圈数：退回 none 以免出现不可用场景
        if saved is None and draft is None and scene["source"] == "manual" and scene["manual_total_laps"] is None:
            scene["source"] = "none"
        return state

    def _write_state(self, state: dict[str, Any]) -> None:
        _atomic_json(self.state_path, state)

    def _commit(self, new_state: dict[str, Any]) -> None:
        self._write_state(new_state)
        self._state = new_state

    def _write_archive(self, reason: str, state_snapshot: dict[str, Any], ts: float) -> Path:
        """把旧状态留档到 history/（不用于 AI；不会被 _load_state 读回）。"""
        moment = datetime.fromtimestamp(ts)
        stamp = moment.strftime("%Y%m%d_%H%M%S") + f"{moment.microsecond // 1000:03d}"
        path = self.history_dir / f"{reason}_{stamp}_{uuid.uuid4().hex[:6]}.json"
        payload = {
            "schema": SCHEMA_VERSION,
            "kind": "gridmind.strategy.archive",
            "archived_at": ts,
            "reason": reason,
            "state": copy.deepcopy(state_snapshot),
        }
        _atomic_json(path, payload)
        return path

    def _emit_events(self, events: list[dict[str, Any]]) -> None:
        sink = self._event_sink
        if not sink:
            return
        for event in events:
            try:
                sink(copy.deepcopy(event))
            except Exception:  # noqa: BLE001 - 主 AI 回调失败不得破坏策略状态
                LOG.exception("strategy event_sink 处理 %s 失败", event.get("type"))

    def _note_new_conflict(self, new_state: dict[str, Any], fresh: dict[str, Any] | None, events: list[dict[str, Any]]) -> None:
        if fresh is None:
            return
        # 新冲突：标记已派发并排队一次事件；后续 observe 不再生成事件。
        fresh["notified"] = True
        events.append({"type": "conflict_started", "conflict_started": True, "conflict": copy.deepcopy(fresh)})

    # ------------------------------------------------------------ 只读快照
    def snapshot(self) -> dict[str, Any]:
        """返回当前完整状态副本（含草稿，仅供页面/主 AI 读取；AI 只应使用 saved）。"""
        with self._lock:
            return copy.deepcopy(self._state)

    # ------------------------------------------------------------ 冲突判定
    def _evaluate_conflict(self, new_state: dict[str, Any], live: dict[str, Any], ts: float) -> dict[str, Any] | None:
        """在当前已绑定的 live 上比较 saved 与实时圈数；返回「新建的冲突」或 None。"""
        saved = new_state.get("saved")
        conflict = new_state.get("conflict")
        if not saved or not saved.get("locked"):
            new_state["conflict"] = None
            return None
        saved_total = int(saved["total_laps"])
        live_total = int(live["total_laps"])
        uid = live["session_uid"]
        if live_total == saved_total:
            # 一致：清除冲突（saved 保持原样、保持锁定）。
            new_state["conflict"] = None
            return None
        # manual 来源（绑定后即比较）或已绑定同 UID 的 telemetry 来源（圈数改变）都走这里。
        if conflict is not None and conflict.get("live_session_uid") == uid and conflict.get("saved_total_laps") == saved_total:
            if conflict.get("live_total_laps") != live_total:
                conflict["live_total_laps"] = live_total
            return None
        fresh = {
            "id": _new_id("cf"),
            "saved_total_laps": saved_total,
            "live_total_laps": live_total,
            "live_session_uid": uid,
            "detected_at": ts,
            "notified": False,
        }
        new_state["conflict"] = fresh
        return fresh

    # ------------------------------------------------------------ 遥测观察
    def observe_live(self, live: dict[str, Any] | None, *, now: float | None = None) -> dict[str, Any]:
        """观察有效 live 正赛遥测（或 None）并返回最新 snapshot。

        * 无有效 live：只把 ``has_live_race`` 置 False；saved/draft/conflict 保留。
        * 尚无绑定 UID：首次 live 绑定当前场次（已存在的手动 saved 保留并按圈数比较）。
        * 同一 UID：更新实测圈数/赛道；已保存策略按圈数变化进入/清除冲突；
          未锁定草稿由遥测接管。
        * 不同 UID：旧场状态留档 history/，新场为未锁定遥测草稿。
        * 新建冲突时 ``event_sink`` 精确收到一次 ``{"type":"conflict_started",...}``。
        """
        ts = _clock(now)
        observed = _normalize_live(live)
        events: list[dict[str, Any]] = []
        with self._lock:
            new = copy.deepcopy(self._state)
            scene = new["scene"]
            if observed is None:
                scene["has_live_race"] = False
                if new != self._state:
                    self._commit(new)
                return copy.deepcopy(self._state)

            uid = observed["session_uid"]
            total = observed["total_laps"]
            scene["has_live_race"] = True
            scene["observed_total_laps"] = total
            if observed["track_id"] is not None:
                scene["track_id"] = observed["track_id"]
            if observed["track_name"]:
                scene["track_name"] = observed["track_name"]
            bound = scene.get("session_uid")
            saved = new.get("saved")

            if bound is None:
                # 尚未绑定任何场次：当前 live 绑定为当前场次。
                scene["session_uid"] = uid
                if saved is not None and saved.get("locked"):
                    # 手动保存但尚未有 live：现在绑定并比较（相等则保持锁定，不等则冲突）。
                    scene["source"] = "telemetry"
                    new["draft"] = None
                    fresh = self._evaluate_conflict(new, observed, ts)
                    self._note_new_conflict(new, fresh, events)
                else:
                    # 无已保存策略：草稿由真实遥测接管（未保存的手动草稿被实测值替换）。
                    new["saved"] = None
                    new["conflict"] = None
                    scene["source"] = "telemetry"
                    scene["manual_total_laps"] = None
                    new["draft"] = _new_draft("telemetry", total, ts)
            elif uid == bound:
                if saved is not None and saved.get("locked"):
                    scene["source"] = "telemetry"
                    draft = new.get("draft")
                    if draft is not None and (draft.get("source") != "revision" or draft.get("revision_of") != saved.get("strategy_id")):
                        new["draft"] = None
                        draft = None
                    fresh = self._evaluate_conflict(new, observed, ts)
                    self._note_new_conflict(new, fresh, events)
                    draft = new.get("draft")
                    if new["conflict"] is None:
                        # live 恢复一致：冲突解除，遗留的修订草稿一并丢弃；saved 不变。
                        if draft is not None:
                            new["draft"] = None
                    elif draft is not None:
                        # 修订约束总圈数跟随最新实测；plans 保持原值（可能不合法，保存前由玩家修正）。
                        if draft.get("total_laps") != total:
                            draft["total_laps"] = total
                            draft["updated_at"] = ts
                else:
                    # 未锁定：草稿由遥测驱动。实测圈数变化时自动保持草稿合法。
                    new["saved"] = None
                    new["conflict"] = None
                    scene["source"] = "telemetry"
                    scene["manual_total_laps"] = None
                    draft = new.get("draft")
                    if draft is None or draft.get("source") != "telemetry":
                        new["draft"] = _new_draft("telemetry", total, ts)
                    elif draft.get("total_laps") != total:
                        draft["total_laps"] = total
                        draft["plans"] = _fit_plans_to_total(draft.get("plans", []), total)
                        draft["updated_at"] = ts
            else:
                # 新场次（UID 变化且不是当前绑定场次）：旧场状态留档，不用于新场。
                if new.get("saved") is not None or new.get("draft") is not None or new.get("conflict") is not None:
                    self._write_archive("new_session", self._state, ts)
                new["saved"] = None
                new["draft"] = None
                new["conflict"] = None
                scene["source"] = "telemetry"
                scene["session_uid"] = uid
                scene["manual_total_laps"] = None
                scene["observed_total_laps"] = total
                new["draft"] = _new_draft("telemetry", total, ts)

            if new != self._state:
                self._commit(new)
            result = copy.deepcopy(self._state)
        self._emit_events(events)
        return result

    # ------------------------------------------------------------ 手动设置
    def begin_manual(self, total_laps: Any) -> dict[str, Any]:
        """强制设置模式：无有效 live 且尚未保存锁定时，以手动总圈数开始编辑（重置为默认模板）。"""
        with self._lock:
            ts = _clock()
            total = validate_total_laps(total_laps)
            new = copy.deepcopy(self._state)
            scene = new["scene"]
            saved = new.get("saved")
            if scene.get("has_live_race"):
                raise StrategyError("当前已有实时正赛遥测，无需强制手动设置", code="live_active", status=409)
            if saved is not None and saved.get("locked"):
                raise StrategyError("本场策略已保存并锁定，不能再次编辑", code="locked", status=409)
            scene["source"] = "manual"
            scene["manual_total_laps"] = total
            scene["has_live_race"] = False
            new["conflict"] = None
            new["draft"] = _new_draft("manual", total, ts)
            self._commit(new)
            return copy.deepcopy(self._state)

    # ------------------------------------------------------------ 草稿
    def _require_edit_total(self, new_state: dict[str, Any], total_laps: Any) -> tuple[int, str]:
        """校验非修订草稿的编辑约束，返回 (合法总圈数, 草稿 source)。"""
        scene = new_state["scene"]
        if scene.get("has_live_race") and isinstance(scene.get("observed_total_laps"), int):
            constraint = int(scene["observed_total_laps"])
            source = "telemetry"
        elif scene.get("source") == "manual" and isinstance(scene.get("manual_total_laps"), int):
            constraint = int(scene["manual_total_laps"])
            source = "manual"
        else:
            raise StrategyError(
                "当前没有有效的正赛遥测或手动设置，无法编辑草稿；请先进入正赛或使用强制设置模式",
                code="no_source", status=409,
            )
        total = validate_total_laps(total_laps)
        if total != constraint:
            label = "实时遥测" if source == "telemetry" else "手动设置"
            raise StrategyError(f"总圈数由当前{label}决定（{constraint} 圈），草稿中不能修改为 {total} 圈", code="total_locked", status=400)
        return total, source

    def update_draft(self, total_laps: Any, plans: Any) -> dict[str, Any]:
        """更新并持久化草稿（不触碰 saved，不发送给 AI）。

        * 已保存锁定：普通编辑返回 409；仅当处于冲突且已 ``request_revision``
          时允许编辑修订草稿（结构合法即可，旧边界可暂时越界，保存时再严格校验）。
        * 未锁定：必须有实时遥测或手动设置来源；``total_laps`` 必须等于当前来源
          的圈数；plans 严格校验。
        """
        with self._lock:
            ts = _clock()
            new = copy.deepcopy(self._state)
            scene = new["scene"]
            saved = new.get("saved")
            draft = new.get("draft")
            if saved is not None and saved.get("locked"):
                is_revision = (
                    new.get("conflict") is not None and draft is not None
                    and draft.get("source") == "revision" and draft.get("revision_of") == saved.get("strategy_id")
                )
                if not is_revision:
                    raise StrategyError("本场策略已保存并锁定，不能再次编辑", code="locked", status=409)
                total = validate_total_laps(total_laps)
                if total != int(draft["total_laps"]):
                    raise StrategyError(
                        f"修订期间总圈数由实时遥测决定（当前为 {draft['total_laps']} 圈），不能修改为 {total} 圈",
                        code="total_locked", status=400,
                    )
                shaped = _validate_draft_shapes(total, plans)
                new["draft"] = {
                    "source": "revision",
                    "total_laps": total,
                    "plans": shaped,
                    "revision_of": draft["revision_of"],
                    "updated_at": ts,
                }
                self._commit(new)
                return copy.deepcopy(self._state)

            total, source = self._require_edit_total(new, total_laps)
            validated = validate_plans(total, plans)
            new["draft"] = {"source": source, "total_laps": total, "plans": validated, "revision_of": None, "updated_at": ts}
            self._commit(new)
            return copy.deepcopy(self._state)

    # ------------------------------------------------------------ 保存
    def save(self, total_laps: Any = None, plans: Any = None) -> dict[str, Any]:
        """保存并锁定策略（返回新 snapshot）。

        * 普通保存：把草稿或传入的 plans 严格校验后写入 ``saved``，``locked=True``，
          ``draft=None``；已锁定后普通保存返回 409。
        * 修订保存：仅当 ``conflict`` 存在且修订草稿在进行中；使用当前实时总圈数
          严格校验，旧 saved 先留档 history/，成功后 revision+1、source=telemetry、
          清除 conflict/draft。
        """
        with self._lock:
            ts = _clock()
            new = copy.deepcopy(self._state)
            scene = new["scene"]
            saved = new.get("saved")
            draft = new.get("draft")

            if saved is not None and saved.get("locked"):
                is_revision = (
                    new.get("conflict") is not None and draft is not None
                    and draft.get("source") == "revision" and draft.get("revision_of") == saved.get("strategy_id")
                )
                if not is_revision:
                    raise StrategyError("本场策略已保存并锁定，不能再次编辑", code="locked", status=409)
                if not (scene.get("has_live_race") and isinstance(scene.get("observed_total_laps"), int)):
                    raise StrategyError("实时正赛遥测已中断，暂时无法保存修订策略；请等待遥测恢复后重试", code="live_unavailable", status=409)
                live_total = int(scene["observed_total_laps"])
                if total_laps is not None:
                    given_total = validate_total_laps(total_laps)
                    if given_total != live_total:
                        raise StrategyError(f"修订后的策略必须使用当前实时总圈数 {live_total} 圈（收到 {given_total} 圈）", code="total_mismatch", status=400)
                raw_plans = plans if plans is not None else draft.get("plans")
                if raw_plans is None:
                    raise StrategyError("没有可保存的修订计划，请先调整计划", code="empty_draft", status=400)
                validated = validate_plans(live_total, raw_plans)
                # 只有全部校验通过后才归档旧 saved；旧策略在新保存成功前持续生效。
                self._write_archive("revision", self._state, ts)
                ids = [p["id"] for p in validated]
                old_active = saved.get("active_plan", "A")
                new_saved = {
                    "strategy_id": saved["strategy_id"],
                    "revision": int(saved["revision"]) + 1,
                    "total_laps": live_total,
                    "source": "telemetry",
                    "plans": validated,
                    "active_plan": old_active if old_active in ids else "A",
                    "saved_at": ts,
                    "locked": True,
                }
                new["saved"] = new_saved
                new["draft"] = None
                new["conflict"] = None
                scene["source"] = "telemetry"
                scene["manual_total_laps"] = None
                self._commit(new)
                return copy.deepcopy(self._state)

            # ---------------- 普通（首次）保存 ----------------
            live_ok = bool(scene.get("has_live_race")) and isinstance(scene.get("observed_total_laps"), int) and MIN_TOTAL_LAPS <= int(scene["observed_total_laps"]) <= MAX_TOTAL_LAPS
            manual_ok = (not live_ok) and scene.get("source") == "manual" and isinstance(scene.get("manual_total_laps"), int) and MIN_TOTAL_LAPS <= int(scene["manual_total_laps"]) <= MAX_TOTAL_LAPS
            if live_ok:
                constraint = int(scene["observed_total_laps"])
                source = "telemetry"
            elif manual_ok:
                constraint = int(scene["manual_total_laps"])
                source = "manual"
            else:
                raise StrategyError("当前没有有效的正赛遥测，也没有手动设置的总圈数，无法保存策略；请进入正赛或使用强制设置模式", code="no_source", status=409)
            if total_laps is not None:
                given_total = validate_total_laps(total_laps)
                if given_total != constraint:
                    label = "实时遥测" if source == "telemetry" else "手动设置"
                    raise StrategyError(f"总圈数必须等于当前{label}的 {constraint} 圈（收到 {given_total} 圈），不能在保存时修改", code="total_mismatch", status=400)
            raw_plans = plans if plans is not None else (draft.get("plans") if isinstance(draft, dict) else None)
            if raw_plans is None:
                raise StrategyError("没有可保存的策略计划，请先编辑草稿", code="empty_draft", status=400)
            validated = validate_plans(constraint, raw_plans)
            new_saved = {
                "strategy_id": _new_id("str"),
                "revision": 1,
                "total_laps": constraint,
                "source": source,
                "plans": validated,
                "active_plan": "A",
                "saved_at": ts,
                "locked": True,
            }
            new["saved"] = new_saved
            new["draft"] = None
            new["conflict"] = None
            if source == "manual":
                scene["source"] = "manual"
                scene["manual_total_laps"] = constraint
                scene["has_live_race"] = False
            else:
                scene["source"] = "telemetry"
                scene["manual_total_laps"] = None
            self._commit(new)
            return copy.deepcopy(self._state)

    # ------------------------------------------------------------ 修订
    def request_revision(self) -> dict[str, Any]:
        """冲突存在且 saved 锁定时，创建可编辑的修订草稿（旧 saved 继续锁定生效）。"""
        with self._lock:
            ts = _clock()
            new = copy.deepcopy(self._state)
            saved = new.get("saved")
            conflict = new.get("conflict")
            draft = new.get("draft")
            if saved is None or not saved.get("locked") or conflict is None:
                raise StrategyError("只有已保存的策略与实时遥测圈数冲突时，才能请求修订", code="revision_not_allowed", status=409)
            if draft is not None and draft.get("source") == "revision" and draft.get("revision_of") == saved.get("strategy_id"):
                # 幂等：保留玩家已经进行的修订编辑
                return copy.deepcopy(self._state)
            total = int(conflict["live_total_laps"])
            scene = new["scene"]
            if scene.get("has_live_race") and isinstance(scene.get("observed_total_laps"), int):
                total = int(scene["observed_total_laps"])
            new["draft"] = {
                "source": "revision",
                "total_laps": total,
                "plans": copy.deepcopy(saved["plans"]),  # 旧边界原样复制：超出新总圈数时保留为非法，保存前须修正
                "revision_of": saved["strategy_id"],
                "updated_at": ts,
            }
            self._commit(new)
            return copy.deepcopy(self._state)

    def cancel_revision(self) -> dict[str, Any]:
        """丢弃修订草稿，保留原 saved 与 conflict（不重复派发冲突事件）；幂等成功。"""
        with self._lock:
            draft = self._state.get("draft")
            if isinstance(draft, dict) and draft.get("source") == "revision":
                new = copy.deepcopy(self._state)
                new["draft"] = None
                self._commit(new)
            return copy.deepcopy(self._state)

    # ------------------------------------------------------------ 激活计划
    def set_active_plan(self, plan_id: str) -> dict[str, Any]:
        """AI 切换当前激活计划（由主 AI 在隐藏控制协议校验后调用）。仅改 saved.active_plan。"""
        with self._lock:
            saved = self._state.get("saved")
            if saved is None or not saved.get("locked"):
                raise StrategyError("尚未保存并锁定策略，无法切换激活计划", code="not_saved", status=409)
            if not isinstance(plan_id, str):
                raise StrategyError("计划名称必须是字符串（例如 A、B、C、D）", code="invalid_plan", status=400)
            norm = plan_id.strip().upper()
            if norm.startswith("PLAN "):
                norm = norm[5:].strip()
            ids = [p["id"] for p in saved["plans"]]
            if norm not in ids:
                raise StrategyError(f"计划 {plan_id or '(空)'} 不存在；可用计划：{'、'.join(ids)}", code="unknown_plan", status=400)
            if saved.get("active_plan") != norm:
                new = copy.deepcopy(self._state)
                new["saved"]["active_plan"] = norm
                self._commit(new)
            return copy.deepcopy(self._state)


# ---------------------------------------------------------------------------
# aiohttp 路由
# ---------------------------------------------------------------------------
def _json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
        headers={"Cache-Control": "no-store"},
    )


def _error_response(err: StrategyError) -> web.Response:
    return _json({"ok": False, "message": err.message, "code": err.code}, err.status)


async def _read_json_body(request: web.Request, *, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.read()
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise StrategyError("请求体不能为空：需要 JSON 对象", code="empty_body", status=400)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise StrategyError("无效的 JSON 请求体", code="invalid_json", status=400)
    if not isinstance(data, dict):
        raise StrategyError("请求体必须是 JSON 对象", code="invalid_json", status=400)
    return data


def _infer_total_from_state(state: dict[str, Any]) -> Any:
    scene = state.get("scene", {})
    if scene.get("has_live_race") and isinstance(scene.get("observed_total_laps"), int):
        return scene["observed_total_laps"]
    if scene.get("source") == "manual" and isinstance(scene.get("manual_total_laps"), int):
        return scene["manual_total_laps"]
    draft = state.get("draft")
    if isinstance(draft, dict):
        return draft.get("total_laps")
    return None


def register_strategy_routes(app: web.Application, store: StrategyStore, live_provider: Callable[[], dict[str, Any] | None]) -> None:
    """由模块自行注册策略 HTTP 处理函数（响应均为 JSON，统一 ``{"ok": bool, "message": str, ...}``）。

    * ``GET  /api/strategy``                 → ``observe_live(live_provider())`` 后返回 ``{"ok":true,"state":...}``
    * ``POST /api/strategy/draft``           body ``{"total_laps":N,"plans":[...]}``
    * ``POST /api/strategy/manual``          body ``{"total_laps":N}``
    * ``POST /api/strategy/save``            body 可选 ``{"total_laps":N,"plans":[...]}``（空 body 保存已有草稿）
    * ``POST /api/strategy/revision``        仅冲突时允许
    * ``POST /api/strategy/revision/cancel`` 丢弃修订草稿，保留旧策略与冲突提示
    """

    def _current_live() -> dict[str, Any] | None:
        if not callable(live_provider):
            return None
        try:
            return live_provider()
        except Exception:  # noqa: BLE001 - 回调异常不应让页面轮询崩溃
            LOG.exception("live_provider 调用失败，按无有效实时遥测处理")
            return None

    async def _get_strategy(_request: web.Request) -> web.Response:
        try:
            snap = store.observe_live(_current_live())
            return _json({"ok": True, "message": "", "state": snap})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("读取策略状态失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    async def _post_draft(request: web.Request) -> web.Response:
        try:
            body = await _read_json_body(request)
            if "plans" not in body:
                raise StrategyError("缺少 plans 字段（策略计划数组）", code="missing_plans", status=400)
            total = body.get("total_laps")
            if total is None:
                total = _infer_total_from_state(store.snapshot())
            snap = store.update_draft(total, body.get("plans"))
            return _json({"ok": True, "message": "草稿已保存到本地（未锁定，不会发送给 AI）", "state": snap})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("更新策略草稿失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    async def _post_manual(request: web.Request) -> web.Response:
        try:
            body = await _read_json_body(request)
            snap = store.begin_manual(body.get("total_laps"))
            return _json({"ok": True, "message": f"已进入手动设置模式（总圈数 {snap['scene']['manual_total_laps']} 圈）", "state": snap})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("进入手动设置模式失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    async def _post_save(request: web.Request) -> web.Response:
        try:
            body = await _read_json_body(request, allow_empty=True)
            total = body.get("total_laps")
            plans = body.get("plans")
            snap = store.save(total, plans)
            return _json({"ok": True, "message": "策略已保存并锁定，现已生效", "state": snap, "saved": True})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("保存策略失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    async def _post_revision(_request: web.Request) -> web.Response:
        try:
            snap = store.request_revision()
            return _json({"ok": True, "message": "已进入修订编辑：原策略在修订保存成功前继续生效", "state": snap})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("请求修订失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    async def _post_revision_cancel(_request: web.Request) -> web.Response:
        try:
            snap = store.cancel_revision()
            return _json({"ok": True, "message": "已取消修订，继续按原策略执行", "state": snap})
        except StrategyError as err:
            return _error_response(err)
        except Exception:  # noqa: BLE001
            LOG.exception("取消修订失败")
            return _json({"ok": False, "message": "服务器内部错误", "code": "internal"}, 500)

    app.router.add_get("/api/strategy", _get_strategy)
    app.router.add_post("/api/strategy/draft", _post_draft)
    app.router.add_post("/api/strategy/manual", _post_manual)
    app.router.add_post("/api/strategy/save", _post_save)
    app.router.add_post("/api/strategy/revision", _post_revision)
    app.router.add_post("/api/strategy/revision/cancel", _post_revision_cancel)


__all__ = [
    "DEFAULT_STRATEGY_DIR",
    "COMPOUNDS",
    "COMPOUND_LABELS",
    "PLAN_IDS",
    "MIN_PLANS",
    "MAX_PLANS",
    "MIN_STOPS",
    "MAX_STOPS",
    "MIN_TOTAL_LAPS",
    "MAX_TOTAL_LAPS",
    "StrategyError",
    "StrategyStore",
    "register_strategy_routes",
    "validate_total_laps",
    "validate_plans",
    "default_pit_laps",
    "default_plans",
    "resize_stops",
]
