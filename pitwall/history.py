"""GRIDMIND 历史会话模块（只读归档 + 唯一的 active 草稿）。

设计要点
========
* 当前实时对话只保存在 ``<root>/active.json`` 这一份 **active 草稿** 里；后续
  实例化 :class:`ConversationStore` 或应用退出/刷新都不会归档或清空它。
* 真正归档只发生在以下显式动作：收到真实比赛结束信号（``mark_session_end``）、
  同一 ``session_uid`` 内会话类别改变（``category_changed``）、新的
  ``session_uid`` 到达（``new_session``）、玩家明确重置对话（``manual_reset``）。
* 每个已归档的对话是 ``<root>/sessions/<id>.json`` 一个独立的只读文件，一条
  对话跨越的多个阶段（Q1→Q2→Q3、P1→P2→P3、SQ1→SQ2→SQ3）合并在同一条记录内。
* 所有写入使用「同目录临时文件 + fsync + os.replace」原子替换；进程内用
  ``threading.RLock`` 串行化读写。读取时损坏的 JSON 只会被跳过，不会让 store
  或应用启动失败（损坏的 active.json 会被改名为 ``*.corrupt-*`` 留档）。

本模块不调用任何模型、不触碰网络、不读取配置/API Key；提供纯 HTTP 只读路由
``register_history_routes``。前端页面见 ``static/history.{html,css,js}``。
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
from typing import Any

from aiohttp import web

LOG = logging.getLogger("gridmind.history")

SCHEMA_VERSION = 1
PROJECT_ROOT = Path(__file__).resolve().parents[1]
#: 默认存储目录（项目根下的 data/history）；测试请显式传入 tmp_path。
DEFAULT_HISTORY_DIR = PROJECT_ROOT / "data" / "history"

#: 会话类别（group）→ 中文类别名。
CATEGORY_LABELS: dict[str, str] = {
    "practice": "练习赛",
    "qualifying": "排位赛",
    "sprint_qualifying": "冲刺排位赛",
    "race": "正赛",
    "time_trial": "计时赛",
    "unknown": "未知会话",
}

#: 归档原因 → 中文原因（manual_reset 在历史页用琥珀/橙色单独强调）。
ARCHIVE_REASON_LABELS: dict[str, str] = {
    "session_ended": "比赛结束",
    "category_changed": "切换比赛阶段",
    "new_session": "新会话",
    "manual_reset": "手动重置对话",
}

#: F1 25 ``m_sessionType`` → 会话类别。0/未知/越界一律归入 unknown。
_PRACTICE_TYPES = (1, 2, 3, 4)
_QUALIFYING_TYPES = (5, 6, 7, 8, 9)
_SPRINT_QUALIFYING_TYPES = (10, 11, 12, 13, 14)
_RACE_TYPES = (15, 16, 17)
_TIME_TRIAL_TYPES = (18,)

#: session_type_id → 默认阶段标签（调用方 meta.phase_label 缺省时使用）。
DEFAULT_PHASE_LABELS: dict[int, str] = {
    1: "练习赛 P1",
    2: "练习赛 P2",
    3: "练习赛 P3",
    4: "短练习赛",
    5: "排位赛 Q1",
    6: "排位赛 Q2",
    7: "排位赛 Q3",
    8: "短排位赛",
    9: "单圈排位赛",
    10: "冲刺排位赛 Q1",
    11: "冲刺排位赛 Q2",
    12: "冲刺排位赛 Q3",
    13: "短冲刺排位赛",
    14: "单圈冲刺排位赛",
    15: "正赛",
    16: "正赛 R2",
    17: "正赛 R3",
    18: "计时赛",
}

ROLE_LABELS: dict[str, str] = {"user": "玩家", "assistant": "工程师", "system": "系统"}

#: 单条消息正文上限（字符）；超出部分截断并明确标注。历史不受实时聊天 160 条裁剪影响。
MAX_MESSAGE_TEXT = 32000
_META_MAX_DEPTH = 4
_META_MAX_ITEMS = 60
_META_MAX_LIST = 50
_META_MAX_TEXT = 1000

_RECORD_ID_RE = re.compile(r"^his_[a-z0-9][a-z0-9_]{2,59}$")
_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")

_MESSAGE_ROLES = {"user", "assistant", "system"}

# ---------------------------------------------------------------------------
# 控制标记清洗：只在历史里保留给玩家看的正文。主 AI 的隐藏控制协议不应进入
# 归档；调用方也会过滤，这里是双保险（宁可多去掉几种已知控制标记写法）。
# ---------------------------------------------------------------------------
_CONTROL_TAG = (
    r"(?:ctrl|control|cmd|command|action|strategy|plan|set_plan|tool_call|function_call|"
    r"tool|function|internal|gm|gridmind|system|directive)(?:[_-][a-z0-9]+)*"
)
_CONTROL_MARKER_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 特殊 token：<|im_start|>、<|system|>、<|endoftext|> 等
    re.compile(r"<\|[^<>|]{0,64}\|>"),
    # 成对隐藏控制标签块：<plan_switch ...>...</plan_switch>、<gm_control>…</gm_control>
    re.compile(
        r"<\s*(?P<tag>" + _CONTROL_TAG + r")\b[^<>]{0,240}>.*?<\s*/\s*(?P=tag)\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    # <<SET_PLAN A>>、<< plan A >> 等双尖括号指令（必须先于单标签模式，避免被拆成 "< >"）
    re.compile(r"<<\s*[A-Za-z_][A-Za-z0-9_\-:]{0,63}(?:\s[^<>]{0,200})?>>"),
    # [[PLAN_SWITCH:A]]、[[strategy ...]] 等双方括号指令
    re.compile(r"\[\[\s*[A-Za-z_][^\[\]]{0,240}\]\]"),
    # {{SET_PLAN A}} 等双花括号指令
    re.compile(r"\{\{\s*[A-Za-z_][^{}]{0,240}\}\}"),
    # [CTRL: ...]、【GRIDMIND：...】、[gm|...] 风格指令
    re.compile(
        r"[\[【]\s*(?:ctrl|control|cmd|command|action|tool|tool_call|function|call|strategy|plan|"
        r"plan_switch|set_plan|gridmind|gm|sys|system|directive)\s*[:：|][^\[\]【】]{0,240}[\]】]",
        re.IGNORECASE,
    ),
    # ⟦...⟧ 隐藏控制块
    re.compile(r"⟦[^⟦⟧]{0,240}⟧"),
    # 单个 / 自闭合控制标签（放最后：<...> 形式最宽泛）
    re.compile(r"<\s*/?\s*" + _CONTROL_TAG + r"(?![\w-])[^<>]{0,240}/?\s*>", re.IGNORECASE),
)

# 不可见的双向/零宽控制字符：清掉以防视觉欺骗或把控制标记藏起来。
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")

# meta 键的敏感词片段（先去掉下划线/连字符/空格后做包含匹配）。
_SENSITIVE_KEY_FRAGMENTS = (
    "apikey", "secret", "password", "passwd", "authorization", "bearer", "credential",
    "cookie", "privatekey", "accesstoken", "refreshtoken", "sessionkey", "authkey",
)
_SENSITIVE_KEYS_EXACT = {"token", "authtoken", "key", "auth", "llmkey", "accesskey"}


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _now() -> float:
    return round(time.time(), 3)


def _coerce_time(value: Any) -> float | None:
    """只接受有限的非负数字时间戳（秒），统一保留 3 位小数。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        if math.isfinite(f) and f >= 0:
            return round(f, 3)
    return None


def _coerce_int(value: Any) -> int | None:
    """严格的整数值：接受整数、整数值浮点与纯整数字符串；拒绝 bool/NaN/小数。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer():
            return int(value)
        return None
    if isinstance(value, str):
        s = value.strip()
        if re.fullmatch(r"[+-]?\d{1,12}", s):
            return int(s)
    return None


def _fmt_ts(ts: float) -> str:
    """本地时间 ``YYYY-MM-DD HH:MM:SS``。"""
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")


def _atomic_json(path: Path, data: Any) -> None:
    """同目录临时文件 → flush/fsync → ``os.replace`` 原子替换（Windows 安全）。"""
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
            except PermissionError as exc:  # 杀毒/索引器短暂占用目标文件时重试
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


def is_valid_record_id(record_id: Any) -> bool:
    """归档记录 ID 只允许 ``his_`` + 小写字母/数字/下划线，杜绝路径穿越。"""
    return isinstance(record_id, str) and bool(_RECORD_ID_RE.fullmatch(record_id))


def classify_session_type(session_type_id: Any) -> str:
    """把 F1 25 的 ``m_sessionType`` 归一为 group 字符串。"""
    tid = _coerce_int(session_type_id)
    if tid is None:
        return "unknown"
    if tid in _PRACTICE_TYPES:
        return "practice"
    if tid in _QUALIFYING_TYPES:
        return "qualifying"
    if tid in _SPRINT_QUALIFYING_TYPES:
        return "sprint_qualifying"
    if tid in _RACE_TYPES:
        return "race"
    if tid in _TIME_TRIAL_TYPES:
        return "time_trial"
    return "unknown"


def default_phase_label(session_type_id: Any) -> str:
    """遥测未给出 ``phase_label`` 时，按会话类型生成的默认阶段标签。"""
    tid = _coerce_int(session_type_id)
    if tid is None:
        return ""
    return DEFAULT_PHASE_LABELS.get(tid, "未知会话")


def strip_control_markers(text: str) -> str:
    """去掉隐藏控制标记（标签块、双方括号、双尖括号、特殊 token 等）。"""
    s = str(text)
    for pattern in _CONTROL_MARKER_PATTERNS:
        s = pattern.sub(" ", s)
    return s


def _sanitize_message_text(raw: Any) -> str:
    """清洗待归档正文：去控制字符/控制标记并规范空白；不解释、不执行任何指令。"""
    if raw is None or isinstance(raw, (bool, dict, list, tuple, set)):
        return ""
    if not isinstance(raw, str):
        raw = str(raw)
    s = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    s = _INVISIBLE_CHARS_RE.sub("", s)
    s = "".join(
        ch for ch in s if ch in "\n\t" or (ord(ch) >= 32 and ord(ch) != 127 and not (0x80 <= ord(ch) <= 0x9F))
    )
    s = strip_control_markers(s)
    lines: list[str] = []
    blank_run = 0
    for line in s.split("\n"):
        line = re.sub(r"[ \t]{2,}", " ", line).rstrip()
        if not line.strip():
            blank_run += 1
            if blank_run <= 2 and lines:
                lines.append("")
            continue
        blank_run = 0
        lines.append(line)
    s = "\n".join(lines).strip()
    if len(s) > MAX_MESSAGE_TEXT:
        s = s[:MAX_MESSAGE_TEXT].rstrip() + "\n…（内容过长，已截断）"
    return s


def _clean_text(value: Any, limit: int = 80) -> str | None:
    """元数据短文本：去控制标记、压平空白；空值返回 None（不编造）。"""
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return None
    s = str(value).replace("\x00", "")
    s = _INVISIBLE_CHARS_RE.sub("", s)
    s = strip_control_markers(s)
    s = " ".join(s.split())
    if not s:
        return None
    return s[:limit]


def _normalize_uid(value: Any) -> str | None:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return None
    s = str(value).strip()
    if not s:
        return None
    return s[:128]


def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.lower())
    if not normalized:
        return False
    if normalized in _SENSITIVE_KEYS_EXACT:
        return True
    return any(fragment in normalized for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _sanitize_meta(value: Any, depth: int = 0) -> Any:
    """meta 白名单式清洗：只保留 JSON 基本类型，过滤敏感键（api key/token/秘密）。"""
    if depth > _META_MAX_DEPTH:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        s = value.replace("\x00", "")
        s = _INVISIBLE_CHARS_RE.sub("", s)
        s = strip_control_markers(s)
        return s[:_META_MAX_TEXT]
    if isinstance(value, (list, tuple)):
        return [_sanitize_meta(item, depth + 1) for item in list(value)[:_META_MAX_LIST]]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _META_MAX_ITEMS:
                break
            if not isinstance(key, str):
                continue
            clean_key = key.strip()[:64]
            if not clean_key or _is_sensitive_key(clean_key):
                continue
            out[clean_key] = _sanitize_meta(item, depth + 1)
        return out
    return None


def _validated_token(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if _TOKEN_RE.fullmatch(norm):
            return norm
    return ""


def _new_message_id() -> str:
    return "msg_" + uuid.uuid4().hex[:12]


def _normalize_message(message: Any, fallback_now: float, *, keep_id: bool = False) -> dict[str, Any] | None:
    """把一条服务层消息归一成安全的归档消息；隐藏/非法/空消息返回 None。"""
    if not isinstance(message, dict):
        return None
    if message.get("hidden_from_player") is True:
        return None
    role = str(message.get("role") or "").strip().lower()
    if role not in _MESSAGE_ROLES:
        return None
    text = _sanitize_message_text(message.get("text"))
    pending = bool(message.get("pending", False))
    # 非流式占位的空消息没有内容，不进入历史。
    if not text and not pending:
        return None
    raw_meta = message.get("meta") if isinstance(message.get("meta"), dict) else {}
    meta = _sanitize_meta(raw_meta)
    if not isinstance(meta, dict):
        meta = {}
    kind = _validated_token(message.get("kind"))
    if not kind:
        kind = "reply" if role in {"user", "assistant"} else "info"
    source = _validated_token(message.get("source"))
    if not source:
        source = _validated_token(meta.get("source"))
    raw_id = message.get("id")
    mid = raw_id.strip() if isinstance(raw_id, str) and _MESSAGE_ID_RE.fullmatch(raw_id.strip()) else ""
    if not mid:
        mid = _new_message_id()
    created_at = _coerce_time(message.get("created_at"))
    if created_at is None:
        created_at = round(float(fallback_now), 3)
    finished_at = _coerce_time(message.get("finished_at"))
    return {
        "id": mid,
        "role": role,
        "kind": kind,
        "source": source,
        "text": text,
        "created_at": created_at,
        "time": _fmt_ts(created_at),
        "pending": pending,
        "interrupted": bool(message.get("interrupted", False)),
        "finished_at": finished_at,
        "meta": meta,
    }


# ---------------------------------------------------------------------------
# 记录结构
# ---------------------------------------------------------------------------
def _new_record_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"his_{stamp}_{uuid.uuid4().hex[:6]}"


def _blank_record(now: float) -> dict[str, Any]:
    ts = round(float(now), 3)
    return {
        "schema": SCHEMA_VERSION,
        "id": _new_record_id(),
        "status": "active",
        "group": "unknown",
        "category_label": CATEGORY_LABELS["unknown"],
        "phase_type_id": None,
        "phase_label": "",
        "phases": [],
        "session_uid": None,
        "track_id": None,
        "track_name": None,
        "driver_name": None,
        "team_name": None,
        "car_number": None,
        "total_laps": None,
        "started_at": ts,
        "updated_at": ts,
        "ended_at": None,
        "archive_reason": None,
        "archive_reason_label": None,
        "messages": [],
    }


def _has_content(record: dict[str, Any]) -> bool:
    return any(isinstance(m, dict) and m.get("text") for m in record.get("messages", []))


def _prepare_archive(record: dict[str, Any], reason: str, now: float) -> dict[str, Any]:
    """生成可写入 sessions/ 的归档副本（不修改传入对象）。"""
    out = copy.deepcopy(record)
    ts = round(float(now), 3)
    out["schema"] = SCHEMA_VERSION
    out["status"] = "archived"
    out["ended_at"] = ts
    out["updated_at"] = ts
    out["archive_reason"] = reason
    out["archive_reason_label"] = ARCHIVE_REASON_LABELS.get(reason, reason)
    messages: list[dict[str, Any]] = []
    for msg in out.get("messages", []):
        if not isinstance(msg, dict):
            continue
        if not msg.get("text"):
            # 从未产出内容的流式占位 / 空消息不进入归档。
            continue
        if msg.get("pending"):
            msg["pending"] = False
            msg["interrupted"] = True
            if msg.get("finished_at") is None:
                msg["finished_at"] = ts
        messages.append(msg)
    out["messages"] = messages
    return out


def _brief(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """轻量 active 摘要（observe_telemetry 每次 tick 返回，避免复制全部消息）。"""
    if record is None:
        return None
    return {
        "id": record.get("id"),
        "status": record.get("status"),
        "group": record.get("group"),
        "category_label": record.get("category_label"),
        "phase_type_id": record.get("phase_type_id"),
        "phase_label": record.get("phase_label"),
        "phases": list(record.get("phases") or []),
        "session_uid": record.get("session_uid"),
        "track_id": record.get("track_id"),
        "track_name": record.get("track_name"),
        "driver_name": record.get("driver_name"),
        "team_name": record.get("team_name"),
        "car_number": record.get("car_number"),
        "total_laps": record.get("total_laps"),
        "started_at": record.get("started_at"),
        "updated_at": record.get("updated_at"),
        "message_count": len(record.get("messages") or []),
        "bound": record.get("session_uid") is not None,
    }


_SUMMARY_FIELDS = (
    "id", "group", "category_label", "phase_label", "session_uid", "track_id", "track_name",
    "driver_name", "team_name", "started_at", "ended_at", "archive_reason", "archive_reason_label",
)


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {field: copy.deepcopy(record.get(field)) for field in _SUMMARY_FIELDS}
    summary["message_count"] = sum(1 for m in record.get("messages", []) if isinstance(m, dict) and m.get("text"))
    summary["phases"] = list(record.get("phases") or [])
    summary["total_laps"] = record.get("total_laps")
    summary["car_number"] = record.get("car_number")
    return summary


def _normalize_loaded_record(raw: Any) -> dict[str, Any] | None:
    """宽容地校验/修复磁盘上的记录；结构不可信时返回 None（调用方跳过该记录）。"""
    if not isinstance(raw, dict):
        return None
    if raw.get("schema") != SCHEMA_VERSION:
        return None
    rid = raw.get("id")
    if not is_valid_record_id(rid):
        return None
    status = raw.get("status")
    if status not in {"active", "archived"}:
        return None
    messages_raw = raw.get("messages")
    if not isinstance(messages_raw, list):
        return None
    group = raw.get("group")
    if group not in CATEGORY_LABELS:
        group = "unknown"
    phases: list[str] = []
    raw_phases = raw.get("phases")
    if isinstance(raw_phases, list):
        for item in raw_phases[:200]:
            label = _clean_text(item, 80)
            if label and label not in phases:
                phases.append(label)
    phase_label = _clean_text(raw.get("phase_label"), 80) or ""
    if phase_label and phase_label not in phases:
        # 阶段标签可能由调用方直接提供而没经过 _apply_meta；保留但不改写经验。
        pass
    messages: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    fallback_now = _coerce_time(raw.get("started_at")) or _now()
    for item in messages_raw[:20000]:
        msg = _normalize_message(item, fallback_now, keep_id=True)
        if msg is None:
            continue
        if msg["id"] in seen_ids:
            msg["id"] = _new_message_id()
        seen_ids.add(msg["id"])
        # 归档记录里不应再带 pending 状态。
        if status == "archived" and msg.get("pending"):
            msg["pending"] = False
            if msg.get("text"):
                msg["interrupted"] = True
        messages.append(msg)
    reason = raw.get("archive_reason")
    if status == "archived":
        reason = reason if reason in ARCHIVE_REASON_LABELS else None
    else:
        reason = None
    started_at = _coerce_time(raw.get("started_at")) or fallback_now
    updated_at = _coerce_time(raw.get("updated_at")) or started_at
    ended_at = _coerce_time(raw.get("ended_at")) if status == "archived" else None
    if status == "archived" and ended_at is None:
        ended_at = updated_at
    track_id = _coerce_int(raw.get("track_id"))
    if track_id is not None and track_id < 0:
        track_id = None
    total_laps = _coerce_int(raw.get("total_laps"))
    if total_laps is not None and total_laps <= 0:
        total_laps = None
    car_raw = raw.get("car_number")
    car_number: Any = _coerce_int(car_raw)
    if car_number is None:
        car_number = _clean_text(car_raw, 12)
    phase_type_id = _coerce_int(raw.get("phase_type_id"))
    return {
        "schema": SCHEMA_VERSION,
        "id": rid,
        "status": status,
        "group": group,
        "category_label": CATEGORY_LABELS[group],
        "phase_type_id": phase_type_id,
        "phase_label": phase_label,
        "phases": phases,
        "session_uid": _normalize_uid(raw.get("session_uid")),
        "track_id": track_id,
        "track_name": _clean_text(raw.get("track_name"), 80),
        "driver_name": _clean_text(raw.get("driver_name"), 60),
        "team_name": _clean_text(raw.get("team_name"), 60),
        "car_number": car_number,
        "total_laps": total_laps,
        "started_at": started_at,
        "updated_at": updated_at,
        "ended_at": ended_at,
        "archive_reason": reason if status == "archived" else None,
        "archive_reason_label": (ARCHIVE_REASON_LABELS.get(reason, str(reason)) if status == "archived" and reason else None),
        "messages": messages,
    }


def _apply_meta(record: dict[str, Any], meta: dict[str, Any], *, allow_category: bool = True) -> tuple[bool, bool]:
    """把非空的遥测元数据写入记录；返回 ``(metadata_updated, phase_added)``。

    ``session_type_id`` 缺失（None/非法）时保留原类别与阶段类型，不会把已知
    类别降级为 unknown；只有提供了整数值才重新归类。
    """
    changed = False
    phase_added = False
    tid = _coerce_int(meta.get("session_type_id"))
    tid_given = tid is not None
    if tid_given and allow_category:
        if record.get("phase_type_id") != tid:
            record["phase_type_id"] = tid
            changed = True
        group = classify_session_type(tid)
        if record.get("group") != group:
            record["group"] = group
            changed = True
        if record.get("category_label") != CATEGORY_LABELS[group]:
            record["category_label"] = CATEGORY_LABELS[group]
            changed = True
    elif tid_given:
        # 仅更新阶段类型，不改类别（用于 uid=None 的极保守路径，当前未启用）。
        if record.get("phase_type_id") != tid:
            record["phase_type_id"] = tid
            changed = True

    label = _clean_text(meta.get("phase_label"), 80)
    if not label and tid_given:
        label = default_phase_label(tid)
    if label:
        if record.get("phase_label") != label:
            record["phase_label"] = label
            changed = True
        phases = record.setdefault("phases", [])
        if label not in phases:
            phases.append(label)
            phase_added = True
            changed = True

    for key, limit in (("track_name", 80), ("driver_name", 60), ("team_name", 60)):
        value = _clean_text(meta.get(key), limit)
        if value is not None and record.get(key) != value:
            record[key] = value
            changed = True

    track_id = _coerce_int(meta.get("track_id"))
    if track_id is not None and 0 <= track_id <= 10_000_000 and record.get("track_id") != track_id:
        record["track_id"] = track_id
        changed = True

    total_laps = _coerce_int(meta.get("total_laps"))
    if total_laps is not None and 1 <= total_laps <= 100_000 and record.get("total_laps") != total_laps:
        record["total_laps"] = total_laps
        changed = True

    car_raw = meta.get("car_number")
    if car_raw is not None and not isinstance(car_raw, (bool, dict, list, tuple, set)):
        car_number: Any = _coerce_int(car_raw)
        if car_number is None:
            car_number = _clean_text(car_raw, 12)
        if car_number is not None and car_number != "" and record.get("car_number") != car_number:
            record["car_number"] = car_number
            changed = True
    return changed, phase_added


# ---------------------------------------------------------------------------
# ConversationStore
# ---------------------------------------------------------------------------
class ConversationStore:
    """线程安全的历史会话存储。

    存储布局::

        <root>/active.json            唯一的 active 草稿（缺失表示当前没有 active）
        <root>/sessions/<id>.json     已归档的只读记录（每条一个文件）

    ``list_sessions/get_session`` 只读 ``sessions/``；active 永远不会出现在
    ``list_sessions()``，``get_session`` 对 active 的 id 返回 ``None``。
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else DEFAULT_HISTORY_DIR
        self.sessions_dir = self.root / "sessions"
        self.active_path = self.root / "active.json"
        self._lock = threading.RLock()
        self._active: dict[str, Any] | None = None
        try:
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            LOG.exception("无法创建历史会话目录：%s", self.sessions_dir)
        self._load_active()

    # ------------------------------------------------------------ 磁盘读写
    def _quarantine(self, path: Path) -> None:
        try:
            target = path.with_name(path.name + f".corrupt-{uuid.uuid4().hex[:8]}")
            os.replace(path, target)
        except OSError:
            LOG.exception("隔离损坏的历史文件失败：%s", path)

    def _load_active(self) -> None:
        path = self.active_path
        if not path.exists():
            self._active = None
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            LOG.warning("active.json 已损坏或无法读取，已隔离并忽略")
            self._quarantine(path)
            self._active = None
            return
        record = _normalize_loaded_record(raw)
        if record is None or record.get("status") != "active":
            LOG.warning("active.json 内容不是有效的 active 记录，已隔离")
            self._quarantine(path)
            self._active = None
            return
        self._active = record

    def _save_active(self) -> None:
        if self._active is None:
            try:
                self.active_path.unlink(missing_ok=True)
            except OSError:
                LOG.exception("删除 active.json 失败")
            return
        _atomic_json(self.active_path, self._active)

    def _archive_path(self, record_id: str) -> Path:
        if not is_valid_record_id(record_id):
            raise ValueError("无效的归档记录 ID")
        return self.sessions_dir / f"{record_id}.json"

    def _write_archive(self, archive: dict[str, Any]) -> None:
        _atomic_json(self._archive_path(archive["id"]), archive)

    def _archive_from(self, working: dict[str, Any], reason: str, now: float) -> dict[str, Any] | None:
        """归档旧记录并返回归档副本；空记录不写历史，返回 None。"""
        archive = _prepare_archive(working, reason, now)
        if not _has_content(archive):
            return None
        # 极端情况：同一记录 id 已存在于 sessions/（手工复制文件）→ 换新 id 防覆盖。
        if self._archive_path(archive["id"]).exists():
            archive["id"] = _new_record_id()
        self._write_archive(archive)
        return copy.deepcopy(archive)

    # ------------------------------------------------------------ 只读快照
    def _copy_active(self) -> dict[str, Any] | None:
        with self._lock:
            return copy.deepcopy(self._active) if self._active is not None else None

    def snapshot_active(self) -> dict[str, Any] | None:
        """返回 active 记录（含全部消息）的深拷贝；没有 active 时返回 None。"""
        return self._copy_active()

    def restore_active(self) -> dict[str, Any] | None:
        """应用启动时恢复 active 草稿；退出/重开不会归档或清空任何 active 内容。"""
        return self._copy_active()

    # ------------------------------------------------------------ 遥测观察
    def observe_telemetry(self, meta: dict[str, Any]) -> dict[str, Any]:
        """观察一次遥测元数据并按归档规则推进状态机。

        返回变化信息（仅作通知用途，调用方不需要保存它）::

            {
              "changed": bool,            # 本次是否修改了 active（需要写盘）
              "created": bool,            # 是否新建了 active 记录
              "bound": bool,              # 本次是否把 session_uid 绑定到 active
              "metadata_updated": bool,   # 是否有元数据字段变化
              "phase_added": bool,        # 是否追加了新的阶段标签
              "archived": dict | None,    # 被归档旧记录的完整副本（空记录不归档）
              "archived_id": str | None,
              "archive_reason": str | None,
              "active": dict | None,      # 最新 active 的轻量摘要（不含 messages）
            }
        """
        if not isinstance(meta, dict):
            meta = {}
        now = _coerce_time(meta.get("now"))
        if now is None:
            now = _now()
        uid = _normalize_uid(meta.get("session_uid"))
        with self._lock:
            old = self._active
            archived: dict[str, Any] | None = None
            created = False
            bound = False
            meta_changed = False
            phase_added = False

            if old is None:
                working = _blank_record(now)
                created = True
                if uid is not None:
                    working["session_uid"] = uid
                    bound = True
                meta_changed, phase_added = _apply_meta(working, meta)
            else:
                working = copy.deepcopy(old)
                current_uid = working.get("session_uid")
                tid = _coerce_int(meta.get("session_type_id"))
                if uid is None:
                    # 未提供 session_uid：只做元数据更新，绝不切换/归档。
                    meta_changed, phase_added = _apply_meta(working, meta)
                elif current_uid is None:
                    # manual_reset 新开的空白 active / 未绑定草稿：绑定当前场次，保留消息。
                    working["session_uid"] = uid
                    bound = True
                    meta_changed, phase_added = _apply_meta(working, meta)
                elif uid == current_uid:
                    new_group = classify_session_type(tid) if tid is not None else working.get("group", "unknown")
                    if tid is not None and new_group != working.get("group"):
                        archived = self._archive_from(working, "category_changed", now)
                        fresh = _blank_record(now)
                        fresh["session_uid"] = uid
                        # 同一场次内类别改变（如同场 Q→R）：环境元数据从旧记录继承，
                        # 本次 meta 仍会覆盖非空字段；消息与类别不会继承。
                        for env_key in ("track_id", "track_name", "driver_name", "team_name", "car_number"):
                            fresh[env_key] = working.get(env_key)
                        working = fresh
                        created = True
                        bound = True
                        meta_changed, phase_added = _apply_meta(working, meta)
                    else:
                        meta_changed, phase_added = _apply_meta(working, meta)
                else:
                    # 不同 session_uid：新场次。
                    archived = self._archive_from(working, "new_session", now)
                    working = _blank_record(now)
                    working["session_uid"] = uid
                    created = True
                    bound = True
                    meta_changed, phase_added = _apply_meta(working, meta)

            changed = created or bound or meta_changed or phase_added or archived is not None or (working != old)
            if changed:
                working["updated_at"] = now
                self._write_active(working)
                self._active = working
            result = {
                "changed": bool(changed),
                "created": bool(created),
                "bound": bool(bound),
                "metadata_updated": bool(meta_changed),
                "phase_added": bool(phase_added),
                "archived": archived,
                "archived_id": archived["id"] if archived else None,
                "archive_reason": archived["archive_reason"] if archived else None,
                "active": _brief(self._active),
            }
            return result

    def _write_active(self, record: dict[str, Any]) -> None:
        _atomic_json(self.active_path, record)

    # ------------------------------------------------------------ 消息
    def append_message(self, message: dict[str, Any]) -> None:
        """追加一条可见消息并立即原子落盘（从不裁剪历史条数）。

        * 当前没有 active 时会先创建一条未绑定遥测的空白 active（不会丢消息）。
        * 隐藏消息（``hidden_from_player=True``）、非法 role、清洗后为空且非
          pending 的消息直接跳过；控制标记被清洗；只持久化白名单字段。
        * 同一 ``id`` 已存在时视为重复提交，忽略。
        """
        if not isinstance(message, dict):
            return
        with self._lock:
            now = _now()
            if self._active is None:
                self._active = _blank_record(now)
            active = self._active
            normalized = _normalize_message(message, now, keep_id=True)
            if normalized is None:
                return
            if any(m.get("id") == normalized["id"] for m in active["messages"]):
                return
            active["messages"].append(normalized)
            active["updated_at"] = now
            self._save_active()

    def update_message(self, message_id: str, **fields: Any) -> None:
        """更新 active 中某条消息；找不到 id 时静默忽略（不抛异常）。

        支持 ``text`` / ``pending`` / ``interrupted`` / ``finished_at`` / ``meta``。
        另接受 ``hidden_from_player=True``：把该消息从 active 中移除（隐藏项不进入
        历史）。更新后若消息文本为空且不再 pending（空回答被取消），该占位被移除。
        """
        if not isinstance(message_id, str) or not message_id:
            return
        with self._lock:
            active = self._active
            if active is None:
                return
            index = next((i for i, m in enumerate(active["messages"]) if m.get("id") == message_id), -1)
            if index < 0:
                return
            if fields.get("hidden_from_player") is True:
                del active["messages"][index]
                active["updated_at"] = _now()
                self._save_active()
                return
            msg = active["messages"][index]
            changed = False
            if "text" in fields:
                text = _sanitize_message_text(fields.get("text"))
                if text != msg.get("text"):
                    msg["text"] = text
                    changed = True
            if "pending" in fields:
                pending = bool(fields.get("pending"))
                if pending != msg.get("pending"):
                    msg["pending"] = pending
                    changed = True
            if "interrupted" in fields:
                interrupted = bool(fields.get("interrupted"))
                if interrupted != msg.get("interrupted"):
                    msg["interrupted"] = interrupted
                    changed = True
            if "finished_at" in fields:
                finished = _coerce_time(fields.get("finished_at"))
                if finished != msg.get("finished_at"):
                    msg["finished_at"] = finished
                    changed = True
            if "meta" in fields and isinstance(fields.get("meta"), dict):
                merged_raw = dict(msg.get("meta") or {})
                merged_raw.update(fields["meta"])
                merged = _sanitize_meta(merged_raw)
                if not isinstance(merged, dict):
                    merged = {}
                if merged != msg.get("meta"):
                    msg["meta"] = merged
                    changed = True
            now = _now()
            if not msg.get("text") and not msg.get("pending"):
                del active["messages"][index]
                changed = True
            elif "pending" in fields and not msg.get("pending") and msg.get("finished_at") is None:
                msg["finished_at"] = now
                changed = True
            if changed:
                active["updated_at"] = now
                self._save_active()

    # ------------------------------------------------------------ 归档动作
    def mark_session_end(self) -> dict[str, Any] | None:
        """收到真实比赛结束信号（SEND）时调用：归档 active，原因 ``session_ended``。

        空记录策略：若 active 不存在或没有任何可见消息，不写历史、直接清除该
        active 并返回 ``None``；否则返回被归档记录（副本），当前 active 变为 None。
        """
        with self._lock:
            active = self._active
            if active is None:
                return None
            now = _now()
            archive = self._archive_from(active, "session_ended", now)
            self._active = None
            self._save_active()
            return archive

    def rotate_for_reset(self, now: float | None = None) -> dict[str, Any] | None:
        """玩家明确重置对话时调用：旧 active 归档为 ``manual_reset`` 并新建空白 active。

        * 旧 active 有任意可见消息（哪怕从未绑定遥测）→ 写归档并返回其副本。
        * 旧 active 为空 / 不存在 → 不写历史、返回 ``None``，仍然新建空白 active。
        * 新 active 是独立的新记录（新的 id、空消息、未绑定遥测），不立即归档。
        """
        ts = _coerce_time(now)
        if ts is None:
            ts = _now()
        with self._lock:
            archived: dict[str, Any] | None = None
            old = self._active
            if old is not None:
                archived = self._archive_from(old, "manual_reset", ts)
            fresh = _blank_record(ts)
            self._active = fresh
            self._write_active(fresh)
            return copy.deepcopy(archived) if archived is not None else None

    # ------------------------------------------------------------ 查询
    def _read_archive_file(self, path: Path) -> dict[str, Any] | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        record = _normalize_loaded_record(raw)
        if record is None or record.get("status") != "archived":
            return None
        if record.get("id") != path.stem:
            return None
        return record

    def list_sessions(self) -> list[dict[str, Any]]:
        """返回所有已归档记录的摘要，按 ``ended_at`` 倒序；损坏/缺失文件被跳过。"""
        with self._lock:
            summaries: list[dict[str, Any]] = []
            try:
                paths = sorted(self.sessions_dir.glob("*.json"))
            except OSError:
                return []
            for path in paths:
                if not path.is_file() or not is_valid_record_id(path.stem):
                    continue
                record = self._read_archive_file(path)
                if record is None:
                    LOG.warning("跳过损坏或无效的历史归档：%s", path.name)
                    continue
                summaries.append(_summary(record))
            summaries.sort(key=lambda s: (float(s.get("ended_at") or 0.0), float(s.get("started_at") or 0.0), str(s.get("id"))), reverse=True)
            return summaries

    def get_session(self, record_id: str) -> dict[str, Any] | None:
        """返回某条已归档记录的完整副本；非法 id、active、缺失或损坏均返回 None。"""
        if not is_valid_record_id(record_id):
            return None
        with self._lock:
            if self._active is not None and self._active.get("id") == record_id:
                return None
            path = self._archive_path(record_id)
            try:
                if not path.is_file():
                    return None
            except OSError:
                return None
            record = self._read_archive_file(path)
            if record is None:
                return None
            return copy.deepcopy(record)


# ---------------------------------------------------------------------------
# aiohttp 只读路由
# ---------------------------------------------------------------------------
def _json_response(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
        headers={"Cache-Control": "no-store"},
    )


def register_history_routes(app: web.Application, store: ConversationStore) -> None:
    """注册只读历史 API（主 AI 把它加入现有 aiohttp 应用，同源由现有中间件负责）。

    * ``GET /api/history/sessions`` → ``{"ok": true, "sessions": [摘要...]}``
    * ``GET /api/history/sessions/{id}`` → ``{"ok": true, "session": {...}}``
      （非法 id 返回 400，不存在/未归档/损坏返回 404，均为 ``{"ok": false, "message": "…"}``）
    """

    async def _list_sessions(_request: web.Request) -> web.Response:
        try:
            sessions = store.list_sessions()
        except Exception:  # noqa: BLE001
            LOG.exception("读取历史会话列表失败")
            return _json_response({"ok": False, "message": "读取历史会话列表失败，请稍后重试"}, 500)
        return _json_response({"ok": True, "sessions": sessions})

    async def _session_detail(request: web.Request) -> web.Response:
        record_id = request.match_info.get("id", "")
        if not is_valid_record_id(record_id):
            return _json_response({"ok": False, "message": "无效的会话 ID"}, 400)
        try:
            record = store.get_session(record_id)
        except Exception:  # noqa: BLE001
            LOG.exception("读取历史会话详情失败：%s", record_id)
            return _json_response({"ok": False, "message": "读取会话详情失败，请稍后重试"}, 500)
        if record is None:
            return _json_response({"ok": False, "message": "会话不存在、尚未归档或已损坏"}, 404)
        return _json_response({"ok": True, "session": record})

    app.router.add_get("/api/history/sessions", _list_sessions)
    app.router.add_get("/api/history/sessions/{id}", _session_detail)


__all__ = [
    "DEFAULT_HISTORY_DIR",
    "CATEGORY_LABELS",
    "ARCHIVE_REASON_LABELS",
    "ROLE_LABELS",
    "ConversationStore",
    "register_history_routes",
    "is_valid_record_id",
    "classify_session_type",
    "default_phase_label",
    "strip_control_markers",
]
