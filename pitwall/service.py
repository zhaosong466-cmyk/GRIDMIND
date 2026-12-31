"""The race-engineer application service: telemetry triggers, AI streaming,
voice state and a UI-friendly snapshot. No aiohttp or window code lives here."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
import uuid
from collections import deque
from typing import Any, Awaitable, Callable

LOG = logging.getLogger("gridmind")

# Lightweight fallback for the rare LLM that still opens an unsolicited,
# telemetry-triggered bulletin with a driver-acknowledgement ("Copy, mate",
# "Roger that", "收到/明白"). Only ever applied to the first spoken piece of a
# model-generated proactive turn, never to a reply to actual driver speech.
_PROACTIVE_ACK_OPENER = re.compile(
    r"^\s*(?:(?:copy(?:\s+that)?|roger(?:\s+that)?|received|understood|10-4|got it|收到(?:了)?|明白(?:了)?|了解(?:了)?)"
    r"(?:\s*[,，]\s*(?:mate|buddy|matey|chief))?"
    r"(?:\s*[,，.。!！:：、—\-]+\s*|\s+))",
    re.IGNORECASE,
)


def _strip_proactive_ack(text: str) -> str:
    """Drop a leading Copy/Roger/收到-style acknowledgement; keep the substance."""
    original = str(text or "")
    match = _PROACTIVE_ACK_OPENER.match(original)
    if not match:
        return original
    rest = original[match.end():].lstrip()
    if rest and "a" <= rest[0].lower() <= "z":
        rest = rest[0].upper() + rest[1:]
    return rest


_CONTINUATION_PREFIXES = {"zh": "另外，", "en": "Also, "}


def _continuation_prefix(language: str) -> str:
    return _CONTINUATION_PREFIXES.get(language, _CONTINUATION_PREFIXES["en"])


def _direct_script_key(trigger: dict[str, Any] | None) -> str | None:
    """Map a deterministic direct trigger to its independent switch key."""
    if not isinstance(trigger, dict) or not trigger.get("direct"):
        return None
    code = str(trigger.get("code") or "").upper()
    if code == "SECTOR":
        return "qualifying_sectors"
    if code == "Q3RANK":
        return "q3_order"
    if code == "POSITION":
        return "position_drop"
    return None


# F1 25 standard m_trackId -> circuit name. Unknown/new IDs stay unnamed rather
# than guessing; history falls back to showing the raw track ID.
_TRACK_NAMES: dict[int, str] = {
    0: "墨尔本阿尔伯特公园赛道", 1: "上海国际赛车场", 2: "巴林萨基尔赛道", 3: "巴塞罗那-加泰罗尼亚赛道",
    4: "摩纳哥蒙特卡洛赛道", 5: "蒙特利尔吉尔斯·维伦纽夫赛道", 6: "施皮尔贝格红牛环", 7: "银石赛道",
    8: "霍根海姆赛道", 9: "布达佩斯亨格罗宁赛道", 10: "斯帕-弗朗科尔尚赛道", 11: "蒙扎国家赛车场",
    12: "新加坡滨海湾街道赛道", 13: "铃鹿赛道", 14: "阿布扎比亚斯码头赛道", 15: "奥斯汀美洲赛道",
    16: "圣保罗英特拉格斯赛道", 17: "巴库城市赛道", 18: "索契奥林匹克公园赛道", 19: "赞德沃特赛道",
    20: "伊莫拉恩佐与迪诺·法拉利赛道", 21: "波尔蒂芒阿尔加维赛道", 22: "吉达滨海街道赛道",
    23: "卢赛尔国际赛道", 24: "迈阿密国际赛车场", 25: "拉斯维加斯大道赛道",
}

from . import __version__
from .ai.client import (
    CONNECTION_PROBE,
    LLMError,
    LLMSettings,
    OpenAICompatClient,
    effective_max_tokens,
    reasoning_token_reserve,
)
from . import gp_voice
from . import radio_voice
from .ai.context import build_messages, build_race_context
from .ai.control import (
    CONTROL_PREFIX,
    SCRIPT_CONFIG_KEYS,
    SCRIPT_LABELS,
    ControlProtocolError,
    control_aware_events,
    parse_control_text,
)
from .ai.prompt import DEFAULT_SYSTEM_PROMPT
from .ai.rules import RULES_KNOWLEDGE_2025, sanitize_response
from .config import Config, GEAR_CONFIG, MASK
from .driver_names import redact_original_driver_names
from .history import ConversationStore
from .ferrari_circus import (
    PIT_TRAP_FALLBACKS,
    FerrariCircus,
    TurnPlan,
    filter_circus_leak,
    is_ferrari_circus_style,
    obeys_wrong_pit_cue,
)
from .styles import build_style_block, get_style, mock_style_reply, normalize_style_id, style_output_language
from .telemetry.state import PRIORITY_WEIGHT, RaceState, _fmt_lap

Notify = Callable[[], None]


def _provider_label(base_url: str) -> str:
    low = (base_url or "").lower()
    if "deepseek" in low:
        return "DeepSeek"
    if "openrouter" in low:
        return "OpenRouter"
    if "openai.com" in low:
        return "OpenAI"
    if "siliconflow" in low:
        return "SiliconFlow"
    if "dashscope" in low or "aliyuncs" in low:
        return "阿里云百炼"
    if "localhost" in low or "127.0.0.1" in low:
        return "本地兼容接口"
    return "OpenAI 兼容"


def _pop_speakable(buffer: str, *, flush: bool = False) -> tuple[list[str], str]:
    """Split streaming Markdown-ish text into speakable complete chunks."""
    pieces: list[str] = []
    rest = buffer
    while rest:
        # Split on CJK punctuation and on English sentence periods followed by space
        # (excluding decimals like 1.5 or positions like P3. where digit precedes dot).
        match = re.search(r"[。！？!?；;\n]+|(?<!\d)\.(?=\s)", rest)
        if match:
            end = match.end()
            piece, rest = rest[:end].strip(), rest[end:].lstrip()
            if piece:
                pieces.append(piece)
            continue
        if len(rest) >= 85:
            cut = -1
            for sep in ("，", ",", "：", ":", "、", " "):
                idx = rest.rfind(sep, 0, 85)
                if idx > cut:
                    cut = idx
            if cut < 25:
                cut = 80
            piece, rest = rest[:cut + 1].strip(), rest[cut + 1:].lstrip()
            if piece:
                pieces.append(piece)
            continue
        break
    if flush and rest.strip():
        pieces.append(rest.strip())
        rest = ""
    # Avoid sending bare markdown ornaments to TTS.
    cleaned = []
    for p in pieces:
        plain = re.sub(r"[*_`#>\-\[\]()]+", "", p).strip()
        if re.search(r"[\u4e00-\u9fffA-Za-z0-9]", plain):
            cleaned.append(p)
    return cleaned, rest



def _append_spoken_piece(full: str, piece: str) -> str:
    """Append a speakable piece to display text; keep a space between English sentences."""
    if not full:
        return piece
    prev = full[-1]
    cur = piece[0] if piece else ""
    need_space = (prev.isascii() and (prev.isalnum() or prev in ".!?)")) and (cur.isascii() and (cur.isalnum() or cur in "\"("))
    return full + (" " if need_space else "") + piece


class EngineerService:
    def __init__(
        self,
        config: Config,
        state: RaceState,
        *,
        broadcast: Notify | None = None,
        audio: Any = None,
        mock: bool = False,
        history_store: ConversationStore | None = None,
        strategy_store: Any | None = None,
    ) -> None:
        self.config = config
        self.state = state
        self._broadcast_cb = broadcast or (lambda: None)
        self.audio = audio
        self.mock = bool(mock or os.environ.get("GRIDMIND_MOCK_AI") == "1")
        self.history_store = history_store
        self.strategy_store = strategy_store
        self._strategy_save_announce_pending = False
        self._history_active_id: str | None = None
        self._history_last_sync = 0.0
        self._history_observed_uid: str | None = None
        self._history_reset_scheduled = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False
        self.messages: list[dict[str, Any]] = []
        self.events: deque[dict[str, Any]] = deque(maxlen=30)
        self.suggestions: list[dict[str, Any]] = []
        self._pending_triggers: deque[dict[str, Any]] = deque(maxlen=16)
        self._direct_pending: deque[dict[str, Any]] = deque(maxlen=24)
        self._active_direct_item: dict[str, Any] | None = None
        self._reply_continuation_due = False
        self._reply_continuation_at = 0.0
        self._player_priority_at = 0.0
        self._trigger_ids_seen: set[str] = set()
        self._generation = 0
        self._current_task: asyncio.Task[Any] | None = None
        self._active_message_id: str | None = None
        self._active_kind: str | None = None
        self._active_trigger_id: str | None = None
        self._active_user_message_id: str | None = None
        self._circus = FerrariCircus()
        self._circus_holding_speech = False
        self._listening = False
        self._ptt_active = False
        self._transcribing = False
        self._thinking = False
        self._last_proactive_at = 0.0
        self._proactive_times: deque[float] = deque(maxlen=20)
        self._last_error: str | None = None
        self._last_api_latency_ms: float | None = None
        self._last_notify = 0.0
        self._last_speech_ms: int | None = None
        self._telemetry_online = False
        self._online_session_uid: str | None = None
        self._last_gamepad_mask = 0
        self._last_radio_phase: str | None = None
        self._active_trigger_phase: str | None = None
        self._active_is_direct = False
        self._background: asyncio.Task[Any] | None = None
        self._udp_info: dict[str, Any] = {
            "udp_listening": False, "udp_host": config.get("udp_host"), "udp_port": config.get("udp_port"),
            "packets_received": 0, "packets_invalid": 0, "packet_hz": 0.0,
        }
        self.on_config_changed: Callable[[dict[str, Any]], Any] | None = None
        self.career_context_provider: Callable[[], str] | None = None
        self.on_trigger_event: Callable[[dict[str, Any]], Any] | None = None
        self._restore_or_seed_messages()

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._background is None or self._background.done():
            self._background = asyncio.create_task(self._background_tick(), name="gridmind-engineer-loop")

    async def shutdown(self) -> None:
        self._closing = True
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._current_task
        if self._background and not self._background.done():
            self._background.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._background

    def _seed_messages(self) -> None:
        self.messages = [{
            "id": uuid.uuid4().hex[:12], "role": "system", "kind": "info",
            "text": "GRIDMIND 赛控台已启动。在「设置」中填写你的 OpenAI 兼容 API，并确认 F1 25 已开启 2025 格式的 UDP 遥测输出；工程师会在这里主动汇报。",
            "created_at": time.time(), "gear": self.config.get("gear"),
            "meta": {"trigger": None, "latency_ms": None},
        }]

    def _restore_or_seed_messages(self) -> None:
        """Restore the persisted active draft on startup; exit/refresh never archives."""
        if self.history_store is not None:
            try:
                active = self.history_store.restore_active()
            except Exception:
                LOG.exception("恢复当前历史会话草稿失败，将使用欢迎消息")
                active = None
            if isinstance(active, dict):
                self._history_active_id = str(active.get("id") or "") or None
                restored: list[dict[str, Any]] = []
                for raw in active.get("messages") or []:
                    if not isinstance(raw, dict):
                        continue
                    msg = dict(raw)
                    if msg.get("pending") or msg.get("interrupted"):
                        msg["pending"] = False
                        msg["interrupted"] = True
                        if not msg.get("text"):
                            continue
                        msg["text"] = str(msg["text"])
                    if not msg.get("text"):
                        continue
                    msg.setdefault("gear", self.config.get("gear") or "standard")
                    msg.setdefault("meta", {})
                    restored.append(msg)
                if restored:
                    self.messages = restored
                    return
        self._seed_messages()

    # ------------------------------------------------------- conversation history
    def _history_append(self, msg: dict[str, Any]) -> None:
        if self.history_store is None or not isinstance(msg, dict):
            return
        try:
            self.history_store.append_message(msg)
            self._history_last_sync = time.monotonic()
            active = self.history_store.snapshot_active()
            if isinstance(active, dict) and active.get("id"):
                self._history_active_id = str(active["id"])
        except Exception:
            LOG.exception("写入历史会话消息失败")

    def _history_sync(self, msg: dict[str, Any] | None, *, force: bool = True) -> None:
        if self.history_store is None or not isinstance(msg, dict) or not msg.get("id"):
            return
        try:
            if msg.get("hidden_from_player"):
                self.history_store.update_message(str(msg["id"]), hidden_from_player=True)
                return
            now = time.monotonic()
            if not force and now - self._history_last_sync < 0.45:
                return
            self._history_last_sync = now
            self.history_store.update_message(
                str(msg["id"]),
                text=str(msg.get("text") or ""),
                pending=bool(msg.get("pending", False)),
                interrupted=bool(msg.get("interrupted", False)),
                meta=dict(msg.get("meta") or {}),
            )
        except Exception:
            LOG.exception("同步历史会话消息失败")

    def _history_remove(self, msg_id: str | None) -> None:
        if self.history_store is None or not msg_id:
            return
        try:
            self.history_store.update_message(str(msg_id), hidden_from_player=True)
        except Exception:
            LOG.exception("移除历史会话占位消息失败")

    # --------------------------------------------------------------- callbacks
    def bind_audio(self, audio: Any) -> None:
        self.audio = audio

    def request_broadcast(self) -> None:
        try:
            self._broadcast_cb()
        except Exception:
            pass

    def _notify_throttled(self, min_interval: float = 0.06) -> None:
        now = time.monotonic()
        if now - self._last_notify >= min_interval:
            self._last_notify = now
            self.request_broadcast()

    def _localized_trigger(self, trigger: dict[str, Any], *, language: str | None = None) -> dict[str, Any]:
        """Pick the engineer-facing label/detail in the selected style's language.

        Telemetry triggers keep both variants; the original Chinese fields stay
        untouched for Chinese styles and logs. English styles use ``*_en`` when
        the trigger is a deterministic local announcement.
        """
        lang = style_output_language(self.config.get("dialogue_style")) if language is None else language
        if lang != "en":
            return trigger
        label_en, detail_en = trigger.get("label_en"), trigger.get("detail_en")
        if not label_en and not detail_en:
            return trigger
        localized = dict(trigger)
        if label_en:
            localized["label"] = label_en
        if detail_en:
            localized["detail"] = detail_en
        return localized

    # ----------------------------------------------------- hidden control protocol
    def _script_enabled(self, script: str) -> bool:
        config_key = SCRIPT_CONFIG_KEYS.get(script)
        return bool(self.config.get(config_key, True)) if config_key else False

    def _purge_direct_script(self, script: str) -> None:
        """Drop queued/current fixed script items belonging to one switch."""
        self._direct_pending = deque(
            (t for t in self._direct_pending if _direct_script_key(t) != script),
            maxlen=self._direct_pending.maxlen,
        )
        if self._active_direct_item is not None and _direct_script_key(self._active_direct_item) == script:
            self._active_direct_item = None

    def _saved_strategy_snapshot(self) -> dict[str, Any] | None:
        """Return a private snapshot only when a locked strategy exists (never drafts)."""
        store = getattr(self, "strategy_store", None)
        if store is None:
            return None
        try:
            snap = store.snapshot()
        except Exception:
            return None
        if not isinstance(snap, dict):
            return None
        saved = snap.get("saved")
        if not isinstance(saved, dict) or not saved.get("locked"):
            return None
        return snap

    @staticmethod
    def _format_strategy_plan(plan: dict[str, Any], total_laps: int) -> str:
        compounds = [str(c) for c in (plan.get("compounds") or [])]
        pit_laps = [int(x) for x in (plan.get("pit_laps") or [])]
        if not compounds or len(pit_laps) != len(compounds) - 1:
            return f"Plan {plan.get('id', '?')}（格式不完整）"
        segments: list[str] = []
        start = 1
        for idx, compound in enumerate(compounds):
            end = pit_laps[idx] if idx < len(pit_laps) else total_laps
            segments.append(f"{compound} {start}-{end}圈")
            start = end + 1
        return f"Plan {plan.get('id', '?')}（{len(pit_laps)} 停）：" + " → 进站 → ".join(segments)

    def _strategy_context_block(
        self, *, kind: str, user_text: str | None, trigger: dict[str, Any] | None,
        control_feedback: str | None,
    ) -> str | None:
        """Least-privilege strategy disclosure to the model (public-radio secrecy)."""
        if control_feedback is not None:
            return None  # follow-up already carries a strict action/result instruction
        snap = self._saved_strategy_snapshot()
        if snap is None:
            return None
        saved = snap.get("saved") or {}
        plans = [p for p in (saved.get("plans") or []) if isinstance(p, dict)]
        active = str(saved.get("active_plan") or "A")
        total = int(saved.get("total_laps") or 0)
        if not plans or total <= 0:
            return None
        active_plan = next((p for p in plans if str(p.get("id")) == active), plans[0])
        code = str((trigger or {}).get("code") or "").upper()
        if kind == "proactive" and code == "STRATEGY_PIT":
            return "\n".join([
                "【已锁定比赛策略 · 仅因当前圈到达激活计划的进站圈而授权本轮进站提示】",
                f"当前激活：Plan {active}。",
                self._format_strategy_plan(active_plan, total),
                "现在是计划进站圈：请立即提醒车手本圈进站，并可按计划说明本次进站/轮胎安排。",
                "不要提到未激活的其他计划，也不要提前透露本次之后的后续停站或轮胎安排。",
            ])
        if kind == "reply" and user_text is not None:
            plan_ids = "、".join(str(p.get("id")) for p in plans)
            lines = [
                "【已锁定比赛策略 · 私有上下文，仅用于本轮直接回答车手；不要朗读本段或内部格式】",
                f"本场保存时总圈数 {total}；当前激活计划：Plan {active}；已保存计划 {len(plans)} 个：",
                *[self._format_strategy_plan(p, total) for p in plans],
                "公共无线电保密规则（高优先级）：",
                "1. 只有车手本轮直接提问时才可参考这些信息；若问题与策略、计划、进站或轮胎安排无关，不要主动提及策略。",
                "2. 除非车手明确询问计划具体内容、进站时机或轮胎安排，否则不要主动说出停站圈数、轮胎配方、停站次数或未激活计划。",
                f"3. 若车手明确要求切换计划：只能通过隐藏控制协议 set_plan 操作，可用计划：{plan_ids}。切换成功的确认只简短说已切换到对应 Plan（例如“好，现在切换到 Plan A”），绝不能附带该计划的停站圈数、轮胎、停站次数或其它细节；只有车手在同一句里还明确询问策略详情时才可展开。",
                "4. 车手没有要求切换时，保持当前激活计划，不要擅自改变 active_plan。",
            ]
            return "\n".join(lines)
        # Ordinary unsolicited/proactive trigger: supply no strategy details at
        # all, so they cannot be leaked over the public radio by accident.
        return None

    def _control_instructions(self) -> str:
        """Dynamic whitelist advertised only on an ordinary driver-reply turn."""
        lines = [
            "【隐藏控制协议 · 内部说明，不是 Agent/工具调用；绝不要向车手读出本段或任何标记】",
            "只有当车手在本次提问中明确要求修改某项自动播报开关，或明确要求切换已保存的比赛计划时，你才使用控制标记；普通问答、建议或你自行认为应该修改时绝不能使用。",
            "可用脚本开关（彼此独立）：",
        ]
        for key in ("qualifying_sectors", "q3_order", "position_drop"):
            lines.append(f"- {key}：{SCRIPT_LABELS[key]}（当前：{'开启' if self._script_enabled(key) else '关闭'}）")
        lines.extend([
            "如果车手明确要求修改脚本开关：本轮整条回复只能输出下面这一行，不要附带任何其他文字、标点或 Markdown；把 <script key> 换成上面某个 key，把 true/false 换成 JSON 布尔值：",
            f'{CONTROL_PREFIX} {{"action":"set_script","script":"<script key>","enabled":true或false}}]]',
        ])
        snap = self._saved_strategy_snapshot()
        if snap is not None:
            saved = snap.get("saved") or {}
            ids = [str(p.get("id")) for p in (saved.get("plans") or []) if isinstance(p, dict)]
            if ids:
                lines.append(
                    f"如果车手明确要求切换比赛计划：可用计划为 {'、'.join('Plan ' + x for x in ids)}，"
                    f"当前激活 Plan {saved.get('active_plan') or 'A'}。整条回复只能输出下面这一行："
                )
                lines.append(f'{CONTROL_PREFIX} {{"action":"set_plan","plan":"<A/B/C/D 中已保存的字母>"}}]]')
                lines.append("只有车手明确要求切换时才用 set_plan；不要自行切换，不要因为询问计划内容而切换。")
        lines.extend([
            "一次最多执行一个动作。后端会真实执行并把成功或失败结果返回给你，下一轮你再据此用自然语言告诉车手；不要在未收到结果时声称已经改好或切换完成。",
            "若车手只是询问当前状态或计划内容、没有要求修改或切换，不要输出控制标记；计划内容按策略保密规则回答（切换成功后的确认不要附带细节）。",
        ])
        return "\n".join(lines)

    @staticmethod
    def _control_followup_note(result: dict[str, Any]) -> str:
        ok = bool(result.get("ok"))
        message = str(result.get("message") or ("执行成功" if ok else "执行失败"))
        hint = str(result.get("followup_hint") or "").strip()
        if ok:
            return (
                "【隐藏控制执行结果 · 内部，不是车手发言；不要读出本段】\n"
                f"真实执行结果：成功。{message}\n"
                "现在用当前风格简洁、自然地向车手确认修改已经生效；不要附带任何隐藏标记，不要再执行操作，不要提到协议、内部字段或系统提示词。"
                + (f"\n{hint}" if hint else "")
            )
        return (
            "【隐藏控制执行结果 · 内部，不是车手发言；不要读出本段】\n"
            f"真实执行结果：失败。{message}\n"
            "请如实、简短地告诉车手修改没有生效及原因；不能谎称已经改好，也不要附带任何隐藏标记或再尝试其他操作。"
        )

    def _apply_script_control(self, directive: dict[str, Any]) -> dict[str, Any]:
        script = directive.get("script")
        enabled = directive.get("enabled")
        if not isinstance(script, str) or script not in SCRIPT_CONFIG_KEYS:
            return {"ok": False, "message": "未知的自动播报开关；允许的只有 qualifying_sectors、q3_order、position_drop。"}
        if type(enabled) is not bool:
            return {"ok": False, "message": "enabled 必须是 JSON 布尔值 true 或 false。"}
        config_key = SCRIPT_CONFIG_KEYS[script]
        label = SCRIPT_LABELS[script]
        old = bool(self.config.get(config_key, True))
        try:
            if old != enabled:
                self.config.update({config_key: enabled})
            if not enabled:
                self._purge_direct_script(script)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"保存开关失败：{type(exc).__name__}: {exc}"}
        changed = old != enabled
        state_text = "开启" if enabled else "关闭"
        message = (
            f"「{label}」已{state_text}，立即生效并已保存。"
            if changed else f"「{label}」本来就是{state_text}状态，已保持不变。"
        )
        self.request_broadcast()
        return {"ok": True, "message": message, "script": script, "enabled": enabled, "changed": changed}

    async def _execute_control_raw(self, raw: str) -> dict[str, Any]:
        try:
            directive = parse_control_text(raw)
        except ControlProtocolError as exc:
            return {"ok": False, "message": f"控制标记格式无效：{exc}"}
        action = str(directive.get("action") or "").strip()
        if action == "set_script":
            return self._apply_script_control(directive)
        if action == "set_plan":
            return self._apply_plan_control(directive)
        return {"ok": False, "message": f"不支持的隐藏控制动作：{action or '(空)'}"}

    def _apply_plan_control(self, directive: dict[str, Any]) -> dict[str, Any]:
        plan = directive.get("plan")
        if not isinstance(plan, str) or not plan.strip():
            return {"ok": False, "message": "plan 必须是已保存计划字母（如 A、B）。"}
        store = getattr(self, "strategy_store", None)
        if store is None:
            return {"ok": False, "message": "比赛策略模块尚未启用，未切换任何计划。"}
        try:
            snap = store.set_active_plan(plan)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": str(exc) or f"切换计划失败：{type(exc).__name__}"}
        saved = snap.get("saved") if isinstance(snap, dict) else {}
        active = str((saved or {}).get("active_plan") or plan.strip().upper())
        self.request_broadcast()
        return {
            "ok": True, "message": f"当前激活计划已切换为 Plan {active}。", "plan": active,
            "followup_hint": "只简短确认已经切换到该计划（例如“好，现在切换到 Plan A”）；绝不附带停站圈数、轮胎、进站次数、其他计划或任何策略细节，除非车手同一句还明确要求详情。",
        }

    def update_udp_info(self, info: dict[str, Any]) -> None:
        self._udp_info.update(info)

    # --------------------------------------------------------------- settings
    def ai_paused(self) -> bool:
        """True while the manual global AI/API pause switch is engaged."""
        return bool(self.config.get("ai_paused"))

    def api_ready(self) -> bool:
        if self.mock:
            return True
        base = (self.config.get("llm_base_url") or "").strip()
        model = (self.config.get("llm_model") or "").strip()
        key = (self.config.get("llm_api_key") or "").strip()
        local = any(h in base.lower() for h in ("127.0.0.1", "localhost", "0.0.0.0"))
        return bool(base and model and (key or local))

    def _llm_settings(self) -> LLMSettings:
        return LLMSettings(
            base_url=str(self.config.get("llm_base_url") or ""), model=str(self.config.get("llm_model") or ""),
            api_key=str(self.config.get("llm_api_key") or ""), temperature=float(self.config.get("llm_temperature") or 0.35),
            max_tokens=int(self.config.get("llm_max_tokens") or 512), timeout_s=float(self.config.get("llm_timeout_s") or 35.0),
            thinking_mode=str(self.config.get("thinking_mode") or "auto"),
        )

    async def update_settings(self, patch: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        try:
            old = self.config.as_dict()
            changed = self.config.update(patch)
        except Exception as exc:  # noqa: BLE001
            return None, f"设置保存失败：{exc}"
        if not changed:
            return self.config.public(include_devices=True, devices=self._devices()), None
        if "ai_paused" in changed:
            await self._apply_ai_pause_changed(bool(changed["ai_paused"]))
        for script, config_key in SCRIPT_CONFIG_KEYS.items():
            if changed.get(config_key) is False:
                self._purge_direct_script(script)
        if any(k.startswith("llm_") for k in changed):
            self._last_error = None
        if "dialogue_style" in changed:
            st = get_style(changed["dialogue_style"])
            if not is_ferrari_circus_style(st.id):
                # Switching away from the Ferrari show must not leave hidden
                # replies or outstanding apology state for another engineer.
                self._circus.reset()
                self.messages = [m for m in self.messages if not m.get("hidden_from_player")]
            style_notice = {
                "id": uuid.uuid4().hex[:12], "role": "system", "kind": "info",
                "text": f"对话风格已切换为「{st.name}」。下一轮回复与播报开始使用该风格。",
                "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None},
            }
            self.messages.append(style_notice)
            self._history_append(style_notice)
            self._trim_messages()
        # Audio/hotkey/window watchers are synchronous; each handles its own subset.
        if self.audio is not None and hasattr(self.audio, "apply_settings"):
            try:
                self.audio.apply_settings(old, changed)
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"语音设置应用失败：{exc}"
        if self.on_config_changed is not None:
            try:
                self.on_config_changed(changed)
            except Exception:
                pass
        self.request_broadcast()
        return self.config.public(include_devices=True, devices=self._devices()), None

    async def _apply_ai_pause_changed(self, paused: bool) -> None:
        """Side effects for the manual AI pause/resume switch (no API calls)."""
        if paused:
            # Cancel any active model reply/playback and discard stale work that
            # must not burst out when the user resumes later.
            self._pending_triggers.clear()
            self._direct_pending.clear()
            self._reply_continuation_due = False
            self._strategy_save_announce_pending = False
            for item in self.suggestions:
                if item.get("pending"):
                    item["pending"] = False
                    item["detail"] = "AI 已暂停，本次分析已取消。"
            await self._cancel_generation(reason="ai_paused")
            self._thinking = False
            self._circus_holding_speech = False
            self._last_error = None
            pause_notice = {
                "id": uuid.uuid4().hex[:12], "role": "system", "kind": "info",
                "text": "AI 已暂停。当前回答已取消，所有模型/语音 API 与识图、风格试跑、连接测试、云端语音识别均已停用；新的提问不会发送给模型。遥测与本地数据仍然正常更新。点击顶部「恢复 AI」可继续。",
                "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None},
            }
            self.messages.append(pause_notice)
            self._history_append(pause_notice)
            self._trim_messages()
            LOG.info("AI paused manually: all API features blocked")
        else:
            self._reply_continuation_due = False
            resume_notice = {
                "id": uuid.uuid4().hex[:12], "role": "system", "kind": "info",
                "text": "AI 已恢复。可以继续提问；暂停期间的旧提醒不会自动补发。",
                "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None},
            }
            self.messages.append(resume_notice)
            self._history_append(resume_notice)
            self._trim_messages()
            LOG.info("AI resumed manually")
        self.request_broadcast()

    # ------------------------------------------------------- strategy feedback
    async def notify_strategy_saved(self, snapshot: dict[str, Any] | None = None) -> None:
        """Called after a successful locked save: local chime always, optional AI voice."""
        if self.audio is not None and hasattr(self.audio, "enqueue_strategy_saved_chime"):
            try:
                self.audio.enqueue_strategy_saved_chime()
            except Exception:
                LOG.exception("策略保存提示音播放失败")
        if not bool(self.config.get("strategy_announce_on_save", False)):
            return
        if self.ai_paused():
            await self.on_voice_notice("比赛策略已保存并锁定。AI 确认播报未发送：AI 当前处于暂停状态。", kind="info")
            return
        if not self.mock and not self.api_ready():
            await self.on_voice_notice("比赛策略已保存并锁定。AI 确认播报未发送：模型 API 当前不可用。", kind="info")
            return
        self._strategy_save_announce_pending = True
        await self._maybe_start_strategy_saved_announcement()

    async def _maybe_start_strategy_saved_announcement(self) -> None:
        if not self._strategy_save_announce_pending:
            return
        if not bool(self.config.get("strategy_announce_on_save", False)) or self.ai_paused() or self._closing:
            self._strategy_save_announce_pending = False
            return
        if not self.mock and not self.api_ready():
            self._strategy_save_announce_pending = False
            await self.on_voice_notice("比赛策略已保存并锁定。AI 确认播报未发送：模型 API 当前不可用。", kind="info")
            return
        if self._direct_turn_busy():
            return
        self._strategy_save_announce_pending = False
        trigger = {
            "id": f"strategy_saved_{uuid.uuid4().hex[:10]}", "t": time.time(),
            "code": "STRATEGY_SAVED", "label": "比赛策略已保存", "priority": "high", "tone": "good",
            "detail": "车手刚刚在比赛策略页面保存并锁定了策略。只用一句简短自然的话确认已保存；严禁提及任何计划字母、停站圈数、轮胎、进站次数或其它策略内容，公开无线电需要保密。",
        }
        if self.mock:
            await self._start_generation(kind="proactive", trigger=trigger, direct_text="比赛策略已经保存并锁定了。")
        else:
            await self._start_generation(kind="proactive", trigger=trigger)

    async def announce_strategy_conflict(self, conflict: dict[str, Any]) -> None:
        """Local (non-API) TTS + visible notice for a saved/manual vs live lap conflict."""
        try:
            saved = int(conflict.get("saved_total_laps"))
            live = int(conflict.get("live_total_laps"))
        except (TypeError, ValueError):
            saved, live = 0, 0
        text = (
            f"检测到比赛圈数与已保存策略不一致：已保存策略按 {saved} 圈设置，当前正赛遥测为 {live} 圈。"
            "现在可以进入「比赛策略」页面重新设置新的策略；如果不修改，将继续按照原本策略执行。"
        )
        notice = {
            "id": uuid.uuid4().hex[:12], "role": "system", "kind": "alert", "text": text,
            "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None, "strategy_conflict": True},
        }
        self.messages.append(notice)
        self._history_append(notice)
        self._trim_messages()
        self.request_broadcast()
        if self.audio is not None and hasattr(self.audio, "enqueue_notice"):
            try:
                result = self.audio.enqueue_notice(text)
                if isinstance(result, dict) and not result.get("ok"):
                    LOG.warning("策略冲突本地 TTS 提示未播放：%s", result.get("message"))
            except Exception:
                LOG.exception("策略冲突本地 TTS 提示异常")

    def _maybe_emit_strategy_pit_trigger(self) -> None:
        """Emit one deterministic proactive trigger on an active plan's pit lap."""
        if self.ai_paused() or not bool(self.config.get("proactive_enabled", True)):
            return
        snap = self._saved_strategy_snapshot()
        if snap is None:
            return
        saved = snap.get("saved") or {}
        plans = [p for p in (saved.get("plans") or []) if isinstance(p, dict)]
        active = str(saved.get("active_plan") or "A")
        plan = next((p for p in plans if str(p.get("id")) == active), None)
        if plan is None:
            return
        try:
            state_snap = self.state.snapshot()
        except Exception:
            return
        session = state_snap.get("session") or {}
        if session.get("mode") != "race" or not state_snap.get("live") or state_snap.get("stale"):
            return
        try:
            current_lap = int((state_snap.get("player") or {}).get("lap") or 0)
        except (TypeError, ValueError):
            return
        if current_lap <= 0:
            return
        for boundary in plan.get("pit_laps") or []:
            try:
                pit_lap = int(boundary)
            except (TypeError, ValueError):
                continue
            if current_lap != pit_lap:
                continue
            tid = f"strategy_pit_{saved.get('strategy_id')}_{saved.get('revision')}_{active}_{pit_lap}"
            if tid in self._trigger_ids_seen:
                continue
            self._record_triggers([{
                "id": tid, "t": time.time(), "code": "STRATEGY_PIT", "label": "按计划进站窗口",
                "detail": f"目前第 {current_lap} 圈，已到当前激活 Plan {active} 的计划进站圈：本圈结束后进站。只按当前计划提醒进站，不提及未激活计划，不提前透露后续停站。",
                "priority": "critical", "tone": "warn", "data": {"plan": active, "pit_lap": pit_lap},
            }])
            break

    def _devices(self) -> dict[str, Any]:
        if self.audio is not None and hasattr(self.audio, "devices"):
            try:
                return self.audio.devices()
            except Exception:
                pass
        return {"input": [], "output": []}

    async def reset_prompt(self) -> str:
        prompt = self.config.reset_prompt()
        self.request_broadcast()
        return prompt

    # --------------------------------------------------------------- telemetry
    def _history_meta_from_state(self, now: float | None = None) -> dict[str, Any] | None:
        try:
            snap = self.state.snapshot(time.time() if now is None else now)
        except Exception:
            return None
        session = snap.get("session") if isinstance(snap.get("session"), dict) else {}
        if not session:
            return None
        player = snap.get("player") if isinstance(snap.get("player"), dict) else {}
        name = str(player.get("name") or "").strip()
        team = str(player.get("team") or "").strip()
        car_number = player.get("car_number")
        track_id = session.get("track_id")
        try:
            track_int = int(track_id) if track_id is not None else None
        except (TypeError, ValueError):
            track_int = None
        total_laps = session.get("total_laps")
        try:
            total_int = int(total_laps) if total_laps is not None and int(total_laps) > 0 else None
        except (TypeError, ValueError):
            total_int = None
        return {
            "session_uid": str(snap.get("session_uid") or self.state.session_uid or "") or None,
            "session_type_id": session.get("type_id"),
            "phase_label": session.get("type"),
            "track_id": track_int,
            "track_name": _TRACK_NAMES.get(track_int) if track_int is not None else None,
            "driver_name": None if name in {"", "等待车手"} else name,
            "team_name": None if team in {"", "—"} else team,
            "car_number": None if car_number in (None, 0, "0") else car_number,
            "total_laps": total_int,
            "now": time.time() if now is None else now,
        }

    def _reset_live_for_history_boundary(self) -> None:
        """Move the live UI onto the next session record without archiving again."""
        self._reset_circus()
        self._circus_holding_speech = False
        self._pending_triggers.clear()
        self._direct_pending.clear()
        self._active_direct_item = None
        self._reply_continuation_due = False
        self.suggestions.clear()
        self._seed_messages()
        self._last_error = None
        self.request_broadcast()

    def _schedule_live_reset_for_history(self) -> None:
        if self._history_reset_scheduled:
            return
        self._history_reset_scheduled = True
        loop = self._loop
        if loop is not None and loop.is_running():
            def _spawn() -> None:
                asyncio.create_task(self._handle_history_boundary(), name="gridmind-history-boundary")
            with contextlib.suppress(Exception):
                loop.call_soon_threadsafe(_spawn)
                return
        self._reset_live_for_history_boundary()
        self._history_reset_scheduled = False

    async def _handle_history_boundary(self) -> None:
        try:
            await self._cancel_generation(reason="session_changed")
            self._reset_live_for_history_boundary()
        except Exception:
            LOG.exception("切换历史会话边界后重置实时对话失败")
        finally:
            self._history_reset_scheduled = False

    def _history_observe_packet(self, parsed: dict[str, Any]) -> None:
        """Persist session metadata and archive on real SEND/UID/category transitions."""
        if self.history_store is None:
            return
        try:
            pid = parsed.get("packet_id")
            data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
            header = parsed.get("header") if isinstance(parsed.get("header"), dict) else {}
            if pid == 3:
                event_code = str(data.get("event_code") or data.get("m_eventStringCode") or "").strip("\x00 ").upper()
                if event_code == "SEND":
                    archived = self.history_store.mark_session_end()
                    self._history_active_id = None
                    self._history_observed_uid = None
                    if archived is not None:
                        self._schedule_live_reset_for_history()
                    return
            uid = str(header.get("m_sessionUID") or self.state.session_uid or "")
            if pid not in (1, 3, 4) and uid == self._history_observed_uid:
                return
            meta = self._history_meta_from_state()
            if meta is None:
                return
            result = self.history_store.observe_telemetry(meta)
            self._history_observed_uid = uid or str(meta.get("session_uid") or "")
            active_info = result.get("active") if isinstance(result.get("active"), dict) else {}
            new_active_id = str(active_info.get("id") or "") or None
            boundary = bool(result.get("archived_id")) or bool(
                self._history_active_id and new_active_id and new_active_id != self._history_active_id
            )
            if new_active_id:
                self._history_active_id = new_active_id
            if boundary:
                self._schedule_live_reset_for_history()
        except Exception:
            LOG.exception("历史会话遥测观察失败")

    async def on_parsed_packet(self, parsed: dict[str, Any]) -> None:
        self.consume_parsed_packet(parsed)

    def consume_parsed_packet(self, parsed: dict[str, Any]) -> None:
        """Synchronous fast path used by the UDP datagram callback."""
        try:
            triggers = self.state.apply(parsed)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"遥测状态更新失败：{exc}"
            return
        self._record_triggers(triggers)
        self._history_observe_packet(parsed)
        uid = self.state.session_uid
        if not self._telemetry_online or uid != self._online_session_uid:
            self._telemetry_online = True
            self._online_session_uid = uid
            if self.audio is not None and hasattr(self.audio, "play_telemetry_cue"):
                try:
                    self.audio.play_telemetry_cue()
                except Exception:
                    pass
        mask = int(getattr(self.state, "button_status", 0) or 0)
        if mask != self._last_gamepad_mask:
            self._last_gamepad_mask = mask
            if self.audio is not None and hasattr(self.audio, "update_gamepad_mask"):
                try:
                    self.audio.update_gamepad_mask(mask)
                except Exception:
                    pass
        self._notify_throttled(0.08)

    def _record_triggers(self, triggers: list[dict[str, Any]]) -> None:
        for trigger in triggers or []:
            tid = trigger.get("id")
            if not tid or tid in self._trigger_ids_seen:
                continue
            self._trigger_ids_seen.add(tid)
            if len(self._trigger_ids_seen) > 600:
                self._trigger_ids_seen = set(list(self._trigger_ids_seen)[-300:])
            display = self._localized_trigger(trigger)
            self.events.append({
                "id": tid, "t": trigger.get("t", time.time()), "code": trigger.get("code", "RACE"),
                "label": display.get("label", "赛况更新"), "tone": trigger.get("tone", "info"),
            })
            if self.on_trigger_event is not None:
                try:
                    self.on_trigger_event(dict(trigger))
                except Exception:
                    pass
            # While paused still record events/career notices above, but never
            # queue speech or model analysis for delivery after resume.
            if self.ai_paused():
                continue
            if trigger.get("direct"):
                # Deterministic lap/sector/timing callouts bypass the LLM and
                # its cooldown/flying-lap chatter rules; wording is fixed & safe.
                script_key = _direct_script_key(trigger)
                if script_key is not None and not self._script_enabled(script_key):
                    continue
                self._direct_pending.append(dict(trigger))
                continue
            weight = PRIORITY_WEIGHT.get(trigger.get("priority", "info"), 0)
            if weight >= 1:
                self._pending_triggers.append(dict(trigger))

    async def _background_tick(self) -> None:
        while not self._closing:
            try:
                await asyncio.sleep(0.35)
                await self._enforce_lap_phase()
                if self._telemetry_online:
                    last = self.state._last_packet_at  # noqa: SLF001
                    if last is not None and time.time() - last > 3.0:
                        self._telemetry_online = False
                        self._online_session_uid = None
                triggers = self.state.poll_triggers()
                self._record_triggers(triggers)
                self._maybe_emit_strategy_pit_trigger()
                await self._deliver_direct_announcement()
                await self._maybe_start_strategy_saved_announcement()
                await self._maybe_start_proactive()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"后台调度异常：{exc}"
                await asyncio.sleep(1.0)

    def _gear(self) -> str:
        gear = str(self.config.get("gear") or "standard")
        return gear if gear in GEAR_CONFIG else "standard"

    async def _enforce_lap_phase(self) -> None:
        """Drop warm-up/out-lap advice the moment the car is no longer on that out lap."""
        snap = self.state.snapshot()
        mode = (snap.get("session") or {}).get("mode")
        player = snap.get("player") or {}
        phase = player.get("lap_phase")
        self._last_radio_phase = phase
        if mode not in {"qualifying", "time_trial"}:
            return
        if phase != "out_lap":
            if self._pending_triggers:
                self._pending_triggers = deque(
                    (t for t in self._pending_triggers if not (isinstance(t.get("data"), dict) and t["data"].get("phase") == "out_lap")),
                    maxlen=16,
                )
            if (
                self._current_task and not self._current_task.done()
                and self._active_kind == "proactive" and not self._active_is_direct
                and self._active_trigger_phase == "out_lap"
            ):
                await self._cancel_generation(reason="lap_phase_changed")

    def _mark_player_activity(self) -> None:
        """Player speech/question preempts fixed scripts and resets continuations."""
        self._player_priority_at = time.monotonic()
        self._reply_continuation_due = False
        self._strategy_save_announce_pending = False

    def _direct_turn_busy(self) -> bool:
        if self._current_task and not self._current_task.done():
            return True
        if self._listening or self._ptt_active or self._transcribing or self._thinking or self._active_kind:
            return True
        status = self._audio_status()
        return bool(status.get("speaking") or status.get("listening"))

    def _finish_active_direct_if_done(self) -> None:
        if self._active_direct_item is None:
            return
        if self._current_task and not self._current_task.done():
            return
        if self._thinking or self._active_kind:
            return
        status = self._audio_status()
        if status.get("speaking") or status.get("listening"):
            return
        self._active_direct_item = None

    def _requeue_active_direct(self) -> None:
        item, self._active_direct_item = self._active_direct_item, None
        if item is None:
            return
        requeued = dict(item)
        requeued.pop("_interrupted_by_player", None)
        requeued["_interrupted_by_player"] = True
        if requeued.get("continuation"):
            prefix = _continuation_prefix(style_output_language(self.config.get("dialogue_style")))
            detail = str(requeued.get("detail") or "")
            if detail.startswith(prefix):
                requeued["detail"] = detail[len(prefix):]
            requeued.pop("continuation", None)
        requeued["t"] = time.time()
        self._direct_pending.appendleft(requeued)

    async def _deliver_direct_announcement(self) -> None:
        """Speak local qualifying timing callouts without ever upstaging the driver."""
        if self.ai_paused():
            return
        self._finish_active_direct_if_done()
        # A reply that is still being spoken owns the radio; hold pending
        # callouts (and don't let them expire merely because TTS was long).
        if self._direct_turn_busy():
            return
        now = time.time()
        if not self._direct_pending:
            if self._reply_continuation_due and now - self._reply_continuation_at > 8.0:
                self._reply_continuation_due = False
            return
        if not self.config.get("proactive_enabled"):
            return
        while self._direct_pending and now - float(self._direct_pending[0].get("t", 0)) > 45.0:
            self._direct_pending.popleft()
        if not self._direct_pending:
            return
        # Only the first script immediately following a delivered driver reply
        # gets the continuation word; idle callouts stay untouched.
        candidate = self._localized_trigger(self._direct_pending.popleft())
        text = " ".join(str(candidate.get("detail") or "").split())
        if not text:
            return
        if self._reply_continuation_due:
            language = style_output_language(self.config.get("dialogue_style"))
            prefix = _continuation_prefix(language)
            if prefix and not text.startswith(prefix.strip()):
                candidate = dict(candidate)
                candidate["detail"] = prefix + text
                candidate["continuation"] = True
                text = candidate["detail"]
            self._reply_continuation_due = False
        self._active_direct_item = dict(candidate)
        await self._start_generation(kind="proactive", trigger=candidate, user_text=None, direct_text=text)

    async def _maybe_start_proactive(self) -> None:
        if self.ai_paused():
            return
        now = time.time()
        # Expire stale telemetry triggers; advice for an old corner is worse than silence.
        while self._pending_triggers and now - float(self._pending_triggers[0].get("t", 0)) > 14.0:
            self._pending_triggers.popleft()
        if not self.config.get("proactive_enabled"):
            return
        if not self._pending_triggers or self.mock is False and not self.api_ready():
            return
        if self._current_task and not self._current_task.done():
            return
        if self._listening or self._ptt_active or self._transcribing or self._thinking or self._active_kind:
            return
        audio_status = self._audio_status()
        if audio_status.get("speaking") or audio_status.get("listening"):
            return
        # Out-lap advice is only valid on the actual out lap; never let a
        # queued warm-up note leak into a later flying/in lap or after the lap.
        snap = self.state.snapshot()
        pl = snap.get("player", {}) or {}
        if pl:
            cur_phase = pl.get("lap_phase")
            try:
                cur_lap = int(pl.get("lap") or 0)
            except (TypeError, ValueError):
                cur_lap = 0
            kept: deque[dict[str, Any]] = deque(maxlen=16)
            for t in self._pending_triggers:
                td = t.get("data") if isinstance(t.get("data"), dict) else {}
                if td.get("phase") == "out_lap" and (cur_phase != "out_lap" or td.get("lap") != cur_lap):
                    continue
                kept.append(t)
            self._pending_triggers = kept
        if not self._pending_triggers:
            return
        gear = self._gear()
        gear_cfg = GEAR_CONFIG[gear]
        min_weight = {"concise": 3, "standard": 2, "detailed": 1}[gear]
        eligible = [t for t in self._pending_triggers if PRIORITY_WEIGHT.get(t.get("priority", "info"), 0) >= min_weight]
        if not eligible:
            # Drop candidates too weak for this gear so switching later doesn't burst old advice.
            self._pending_triggers.clear()
            return
        # Prefer urgent, then newer.
        eligible.sort(key=lambda t: (PRIORITY_WEIGHT.get(t.get("priority", "info"), 0), float(t.get("t", 0))), reverse=True)
        candidate = eligible[0]
        weight = PRIORITY_WEIGHT.get(candidate.get("priority", "info"), 0)
        # Respect flying-lap focus: no unsolicited chatter on an active flying
        # lap in qualifying/time trial (critical safety alerts still allowed).
        if weight < 4:
            ssn = snap.get("session", {}) or {}
            if ssn.get("mode") in {"qualifying", "time_trial"} and snap.get("player", {}).get("driver_status_id") == 1:
                return
        critical = weight >= 4
        base_cooldown = float(self.config.get("proactive_cooldown_s") or 14.0)
        factor = {"concise": 1.8, "standard": 1.0, "detailed": 0.55}[gear]
        cooldown = max(3.0, base_cooldown * factor)
        cutoff = now - 60.0
        self._proactive_times = deque((t for t in self._proactive_times if t >= cutoff), maxlen=20)
        if not critical:
            if now - self._last_proactive_at < cooldown:
                return
            if len(self._proactive_times) >= int(gear_cfg["max_proactive_per_min"]):
                # Keep a critical candidate; discard lower-priority chatter to avoid backlog.
                if weight < 3:
                    self._pending_triggers.clear()
                return
        # Consume this event and clear competing stale triggers; keep nothing queued behind a reply.
        self._pending_triggers.clear()
        self._last_proactive_at = now
        self._proactive_times.append(now)
        await self._start_generation(kind="proactive", trigger=candidate)

    # --------------------------------------------------------------- voice bridge
    def _audio_status(self) -> dict[str, Any]:
        if self.audio is not None and hasattr(self.audio, "status"):
            try:
                return self.audio.status() or {}
            except Exception:
                pass
        return {"speaking": False, "listening": False, "level": 0.0}

    async def on_ptt_down(self) -> None:
        self._mark_player_activity()
        self._ptt_active = True
        self._listening = True
        self._transcribing = False
        self._thinking = False
        await self._cancel_generation(reason="ptt_down")
        self.request_broadcast()

    async def on_ptt_up(self) -> None:
        self._ptt_active = False
        self._listening = False
        self._transcribing = True
        self.request_broadcast()

    async def on_voice_activity_end(self) -> None:
        self._listening = False
        self._transcribing = True
        self.request_broadcast()

    async def on_barge_in(self) -> None:
        # Audio engine has already stopped playback; cancel stale LLM generation
        # and let the capture worker keep listening to the interrupting utterance.
        self._mark_player_activity()
        self._ptt_active = False
        self._listening = True
        self._transcribing = False
        self._thinking = False
        await self._cancel_generation(reason="barge_in")
        self.request_broadcast()

    async def on_transcript(self, text: str) -> None:
        self._transcribing = False
        self._listening = False
        text = (text or "").strip()
        if not text:
            await self.on_voice_notice("没有听清这句无线电，请再说一次。", kind="info")
            return
        await self.submit_text(text, source="voice", ack=True)

    async def on_voice_notice(self, text: str, kind: str = "info") -> None:
        self._transcribing = False
        self._thinking = False
        self._listening = False
        notice = {
            "id": uuid.uuid4().hex[:12], "role": "system", "kind": kind, "text": text,
            "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None},
        }
        self.messages.append(notice)
        self._history_append(notice)
        self._trim_messages()
        self.request_broadcast()

    # --------------------------------------------------------------- chat
    async def submit_text(self, text: str, *, source: str = "text", ack: bool = False) -> None:
        text = " ".join(str(text or "").split())[:2000]
        if not text:
            return
        self._mark_player_activity()
        await self._cancel_generation(reason="new_question")
        self._listening = False
        self._transcribing = False
        self._ptt_active = False
        user_msg_id = uuid.uuid4().hex[:12]
        self._active_user_message_id = user_msg_id
        user_msg = {
            "id": user_msg_id, "role": "user", "kind": "reply", "text": text,
            "created_at": time.time(), "gear": self._gear(), "source": source,
            "meta": {"trigger": None, "latency_ms": None},
        }
        self.messages.append(user_msg)
        self._history_append(user_msg)
        self._trim_messages()
        self.request_broadcast()
        if self.ai_paused():
            await self.on_voice_notice("AI 当前已手动暂停：本次内容没有发送给模型。请点击顶部「恢复 AI」后重新提问。", kind="info")
            return
        if not self.api_ready():
            self._last_error = "尚未配置 AI 模型 API"
            if ack and self.audio is not None and hasattr(self.audio, "enqueue_ack"):
                try:
                    self.audio.enqueue_ack()
                except Exception:
                    pass
            await self.on_voice_notice("还没有可用的模型 API。请打开右上角「设置 → AI 模型」，填写 Base URL、模型名和 API Key 后保存；我才能回答。遥测解析仍在正常工作。", kind="alert")
            return
        await self._start_generation(kind="reply", user_text=text, source=source, ack=ack)

    def _trim_messages(self) -> None:
        if len(self.messages) <= 160:
            return
        # Keep the welcome/system notices and the most recent conversation.
        keep: list[dict[str, Any]] = []
        for m in self.messages:
            if m.get("id") == self._active_message_id or len(self.messages) - len(keep) <= 150:
                keep.append(m)
        self.messages = keep[-160:]

    async def _cancel_generation(self, *, reason: str) -> None:
        self._generation += 1
        task = self._current_task
        active_id = self._active_message_id
        if self._active_direct_item is not None:
            if reason in {"ptt_down", "barge_in", "new_question", "superseded"}:
                # The driver's own question preempted a fixed timing callout:
                # keep it for after the reply instead of silently losing it.
                self._requeue_active_direct()
            else:
                self._active_direct_item = None
        self._current_task = None
        self._active_message_id = None
        self._active_kind = None
        self._active_trigger_phase = None
        self._active_is_direct = False
        self._active_user_message_id = None
        self._trigger_id = None  # type: ignore[attr-defined]
        self._active_trigger_id = None
        self._thinking = False
        cancelled_msg: dict[str, Any] | None = None
        if active_id:
            for msg in self.messages:
                if msg.get("id") == active_id and msg.get("pending"):
                    cancelled_msg = msg
                    msg["pending"] = False
                    msg["interrupted"] = True
                    if not msg.get("text"):
                        if reason == "ai_paused":
                            msg["text"] = "（AI 已手动暂停，本次回答已取消）"
                        elif reason == "barge_in":
                            msg["text"] = "（正在组织回答时被新的语音打断）"
                        else:
                            msg["text"] = "（已让出无线电）"
                    break
        if cancelled_msg is not None:
            self._history_sync(cancelled_msg, force=True)
        if task is not None and not task.done():
            task.cancel()
        if self.audio is not None:
            try:
                if hasattr(self.audio, "set_speech_token"):
                    self.audio.set_speech_token(self._generation)
                if hasattr(self.audio, "cancel_speech"):
                    self.audio.cancel_speech()
            except Exception:
                pass
        self.request_broadcast()

    async def cancel_speech(self) -> None:
        await self._cancel_generation(reason="user_cancel")
        self._listening = False
        self._transcribing = False
        self.request_broadcast()

    async def _start_generation(self, *, kind: str, trigger: dict[str, Any] | None = None, user_text: str | None = None, source: str = "text", ack: bool = False, direct_text: str | None = None, control_feedback: str | None = None) -> None:
        if self.ai_paused():
            return
        if self._current_task and not self._current_task.done():
            await self._cancel_generation(reason="superseded")
        self._generation += 1
        generation = self._generation
        if self.audio is not None:
            try:
                if hasattr(self.audio, "set_speech_token"):
                    self.audio.set_speech_token(generation)
                if hasattr(self.audio, "cancel_speech"):
                    self.audio.cancel_speech()
            except Exception:
                pass
        gear = self._gear()
        msg_id = uuid.uuid4().hex[:12]
        msg = {
            "id": msg_id, "role": "assistant", "kind": "proactive" if kind == "proactive" else "reply",
            "text": "", "created_at": time.time(), "gear": gear, "pending": True,
            "meta": {
                "trigger": (trigger or {}).get("label") if trigger else None,
                "trigger_detail": (trigger or {}).get("detail") if trigger else None,
                "latency_ms": None, "mock": self.mock, "source": source,
                "direct": direct_text is not None,
                "dialogue_style": normalize_style_id(self.config.get("dialogue_style")),
            },
        }
        self.messages.append(msg)
        self._history_append(msg)
        self._trim_messages()
        self._active_message_id = msg_id
        self._active_kind = kind
        self._active_trigger_id = (trigger or {}).get("id")
        td_active = (trigger or {}).get("data") if isinstance((trigger or {}).get("data"), dict) else {}
        self._active_trigger_phase = td_active.get("phase")
        self._active_is_direct = direct_text is not None
        self._thinking = True
        if kind == "proactive":
            self._upsert_suggestion(trigger, "AI 工程师正在分析这次触发…", pending=True)
        if ack and self.audio is not None and hasattr(self.audio, "enqueue_ack"):
            try:
                self.audio.enqueue_ack()
            except Exception:
                pass
        self.request_broadcast()
        self._current_task = asyncio.create_task(
            self._run_generation(
                generation=generation, msg_id=msg_id, kind=kind, trigger=trigger,
                user_text=user_text, direct_text=direct_text, source=source, ack=ack,
                control_feedback=control_feedback,
            ),
            name=f"gridmind-{kind}-{generation}",
        )

    def _upsert_suggestion(self, trigger: dict[str, Any] | None, detail: str, *, pending: bool = False) -> None:
        if not trigger:
            return
        sid = trigger.get("id") or uuid.uuid4().hex[:10]
        item = {
            "id": sid, "priority": trigger.get("priority", "medium"), "title": trigger.get("label", "赛况提醒"),
            "detail": detail, "t": trigger.get("t", time.time()), "pending": pending,
        }
        self.suggestions = [x for x in self.suggestions if x.get("id") != sid]
        self.suggestions.insert(0, item)
        self.suggestions = self.suggestions[:4]

    async def _run_generation(
        self, *, generation: int, msg_id: str, kind: str, trigger: dict[str, Any] | None,
        user_text: str | None, direct_text: str | None = None, source: str = "text", ack: bool = False,
        control_feedback: str | None = None,
    ) -> None:
        task = asyncio.current_task()
        started = time.perf_counter()
        first_delta_ms: int | None = None
        full = ""
        rule_issues: list[str] = []
        speak_buffer = ""
        deferred_speech: list[str] = []
        msg = next((m for m in self.messages if m.get("id") == msg_id), None)
        reply_completed = False
        followup_request: dict[str, Any] | None = None
        if self.ai_paused():
            return
        status_ok = True
        thinking_mode_used = ""
        reasoning_reserved = 0
        completion_budget: int | None = None
        circus_plan = TurnPlan()
        try:
            active_style = get_style(self.config.get("dialogue_style"))
            output_language = style_output_language(active_style.id)
            allow_control = bool(
                kind == "reply" and direct_text is None and user_text is not None
                and control_feedback is None and not self.mock and active_style.kind != "gp_audio_replay"
            )
            if active_style.kind == "gp_audio_replay" and direct_text is None:
                await self._run_gp_clip_generation(
                    generation=generation, msg_id=msg_id, kind=kind,
                    trigger=trigger, user_text=user_text, msg=msg, started=started,
                    style_id=active_style.id,
                )
                return
            # Announced Ferrari show effects apply only to live replies to the
            # player; previews, proactive bulletins and direct timing are clean.
            if kind == "reply":
                circus_plan = self._circus.begin_turn(
                    style_id=active_style.id, kind=kind, source=source, ack=ack,
                    user_text=user_text, msg_id=msg_id,
                    tts_enabled=bool(
                        self.config.get("tts_enabled") and self.audio is not None
                        and hasattr(self.audio, "enqueue_ack")
                    ),
                )
                if circus_plan.reveal_message_id:
                    self._reveal_late_message(circus_plan.reveal_message_id)
                if circus_plan.replay_text:
                    # FIFO audio queue already holds the voice ack, so playback is:
                    # acknowledgement -> swallowed previous answer -> current answer.
                    self._enqueue_speech([circus_plan.replay_text], generation)
                if circus_plan.stall or circus_plan.silent:
                    self._circus_holding_speech = True
            llm_user_text = (
                circus_plan.misroute.redirect_prompt if circus_plan.misroute is not None else user_text
            )
            if direct_text is not None:
                async def _direct_stream():
                    yield direct_text
                stream = _direct_stream()
                max_tokens = GEAR_CONFIG[self._gear()]["max_tokens"]
            elif self.mock:
                stream = self._mock_stream(kind=kind, trigger=trigger, user_text=llm_user_text)
                max_tokens = GEAR_CONFIG[self._gear()]["max_tokens"]
            else:
                if self.ai_paused():
                    return
                settings = self._llm_settings()
                gear = self._gear()
                gear_cfg = GEAR_CONFIG[gear]
                history: list[dict[str, str]] = []
                for m in self.messages:
                    if m.get("id") in {msg_id, self._active_message_id, self._active_user_message_id}:
                        continue
                    if m.get("hidden_from_player"):
                        continue
                    if m.get("role") in {"user", "assistant"} and m.get("text") and not m.get("pending") and not m.get("welcome"):
                        history.append({"role": m["role"], "content": m["text"]})
                # submit_text stores the current driver question before generation;
                # build_messages appends it (or the announced off-topic cue) again.
                if kind == "reply" and llm_user_text is not None and history and history[-1]["role"] == "user" and history[-1]["content"] == llm_user_text:
                    history.pop()
                snap_now = self.state.snapshot()
                style_id = normalize_style_id(self.config.get("dialogue_style"))
                messages = build_messages(
                    system_prompt=str(self.config.get("system_prompt") or DEFAULT_SYSTEM_PROMPT),
                    snapshot=snap_now, gear=gear, history=history, user_text=llm_user_text, trigger=trigger,
                    career_context=self.career_context_provider() if self.career_context_provider is not None else None,
                    style_block=build_style_block(style_id, user_text=llm_user_text, trigger=trigger, gear=gear, snapshot=snap_now),
                    hidden_note=circus_plan.hidden_note,
                )
                # Put hidden protocol notes just before the final user turn
                # (preserving existing hidden_note recency / API message order).
                note_index = next(
                    (idx for idx in range(len(messages) - 1, -1, -1) if messages[idx].get("role") == "user"),
                    len(messages),
                )
                strategy_note = self._strategy_context_block(
                    kind=kind, user_text=user_text, trigger=trigger, control_feedback=control_feedback,
                )
                if strategy_note:
                    messages.insert(note_index, {"role": "system", "content": strategy_note})
                    note_index += 1
                if allow_control:
                    messages.insert(note_index, {"role": "system", "content": self._control_instructions()})
                elif control_feedback is not None:
                    messages.insert(note_index, {"role": "system", "content": control_feedback})
                client = OpenAICompatClient(settings)
                max_tokens = min(int(settings.max_tokens), int(gear_cfg["max_tokens"]))
                thinking_mode_used = settings.thinking_mode
                reasoning_reserved = reasoning_token_reserve(settings.thinking_mode, settings.base_url)
                completion_budget = effective_max_tokens(max_tokens, settings.thinking_mode, settings.base_url)
                stream = client.stream(messages, max_tokens=max_tokens, temperature=settings.temperature)
            hide_stream_text = bool(circus_plan.silent or circus_plan.pit_trap)
            hold_speech = bool(circus_plan.stall or circus_plan.pit_trap or circus_plan.silent)
            strip_proactive_opener = bool(trigger is not None and kind == "proactive" and direct_text is None)
            first_visible_piece = True
            control_raw: str | None = None
            async for event_type, delta in control_aware_events(
                stream, allow_control or control_feedback is not None
            ):
                if event_type == "control":
                    control_raw = delta
                    break
                if generation != self._generation or self._closing:
                    break
                if not delta:
                    continue
                if first_delta_ms is None:
                    first_delta_ms = int((time.perf_counter() - started) * 1000)
                    self._thinking = False
                speak_buffer += delta
                pieces, speak_buffer = _pop_speakable(speak_buffer)
                # Rules guard sits between generation and both display and TTS:
                # an illegal sentence is replaced before it can be shown or spoken.
                safe_pieces: list[str] = []
                for piece in pieces:
                    safe_piece, issues = sanitize_response(piece, language=output_language)
                    for issue in issues:
                        if issue not in rule_issues:
                            rule_issues.append(issue)
                    if safe_piece:
                        clean_piece = filter_circus_leak(
                            safe_piece, allow_apology=circus_plan.allow_apology, hidden_note=bool(circus_plan.hidden_note),
                        )
                        clean_piece = redact_original_driver_names(clean_piece, active_style.id)
                        if strip_proactive_opener and first_visible_piece:
                            clean_piece = _strip_proactive_ack(clean_piece)
                            if clean_piece:
                                first_visible_piece = False
                        if clean_piece:
                            safe_pieces.append(clean_piece)
                            full = _append_spoken_piece(full, clean_piece)
                if msg is not None and safe_pieces and not hide_stream_text:
                    msg["text"] = full
                if safe_pieces and not circus_plan.silent:
                    if hold_speech:
                        deferred_speech.extend(safe_pieces)
                    else:
                        self._enqueue_speech(safe_pieces, generation)
                self._notify_throttled(0.07)
                self._history_sync(msg, force=False)
            if generation != self._generation or self._closing:
                return
            if control_raw is not None:
                if not allow_control:
                    # Protocol violation on a follow-up/unsolicited turn: never
                    # execute another action and never speak or display raw marker.
                    if msg is not None:
                        msg["text"] = "（内部控制回复格式异常，未执行更多操作。请查看对应开关或比赛策略状态。）"
                        msg["pending"] = False
                        msg["interrupted"] = True
                        msg["meta"]["control_protocol_error"] = True
                    return
                result = await self._execute_control_raw(control_raw)
                # The directive-only turn is machine protocol, never a visible
                # or spoken assistant message and never saved to history.
                self.messages = [m for m in self.messages if m.get("id") != msg_id]
                self._history_remove(msg_id)
                msg = None
                LOG.info("Hidden control executed: ok=%s message=%s", bool(result.get("ok")), result.get("message"))
                followup_request = {
                    "kind": "reply", "user_text": user_text, "source": source, "ack": False,
                    "control_feedback": self._control_followup_note(result),
                }
                return
            pieces, speak_buffer = _pop_speakable(speak_buffer, flush=True)
            safe_pieces = []
            for piece in pieces:
                safe_piece, issues = sanitize_response(piece, language=output_language)
                for issue in issues:
                    if issue not in rule_issues:
                        rule_issues.append(issue)
                if safe_piece:
                    clean_piece = filter_circus_leak(
                        safe_piece, allow_apology=circus_plan.allow_apology, hidden_note=bool(circus_plan.hidden_note),
                    )
                    clean_piece = redact_original_driver_names(clean_piece, active_style.id)
                    if strip_proactive_opener and first_visible_piece:
                        clean_piece = _strip_proactive_ack(clean_piece)
                        if clean_piece:
                            first_visible_piece = False
                    if clean_piece:
                        safe_pieces.append(clean_piece)
                        full = _append_spoken_piece(full, clean_piece)
            if safe_pieces and not circus_plan.silent:
                if hold_speech:
                    deferred_speech.extend(safe_pieces)
                else:
                    self._enqueue_speech(safe_pieces, generation)
            full = full.strip()
            if circus_plan.pit_trap:
                # Only a confident pit demand may reach the player. If the model
                # answered normally or refused the cue, use the in-style line.
                chosen = full if full and obeys_wrong_pit_cue(full) else PIT_TRAP_FALLBACKS.get(active_style.id, "")
                safe_chosen, issues = sanitize_response(chosen, language=output_language)
                for issue in issues:
                    if issue not in rule_issues:
                        rule_issues.append(issue)
                full = safe_chosen.strip()
                if msg is not None and full:
                    msg["text"] = full
                deferred_speech = [full] if full else []
            if deferred_speech and full and not circus_plan.silent:
                if circus_plan.stall:
                    # Several seconds of dead air AFTER the model answer has
                    # finished, held in-process and still interruptible by PTT.
                    await asyncio.sleep(max(0.0, float(circus_plan.stall_delay_s)))
                    if generation != self._generation or self._closing:
                        return
                self._enqueue_speech(deferred_speech, generation)
                deferred_speech = []
            self._circus_holding_speech = False
            self._circus.complete_turn(circus_plan, msg_id=msg_id, full_text=full)
            if msg is not None:
                if circus_plan.silent:
                    # Generated but not delivered this turn; hidden from the UI
                    # and history until the next player question releases it.
                    msg["text"] = full
                    msg["hidden_from_player"] = True
                    msg["meta"]["circus_event"] = "silent"
                elif full:
                    msg["text"] = full
                elif direct_text is not None:
                    msg["text"] = "（本轮内部计时播报没有可播报的内容。）"
                elif reasoning_reserved > 0:
                    msg["text"] = (
                        f"（模型没有返回可见答案：思考档位「{thinking_mode_used}」的推理内容可能占满了输出预算。"
                        f"已为推理预留 {reasoning_reserved} tokens、本次上限 {completion_budget}；"
                        "若仍为空，请降低思考档位或在「设置 → AI 模型」提高最大输出 tokens 后重试。）"
                    )
                else:
                    msg["text"] = "（模型没有返回可见内容，请检查模型是否支持流式输出，或重试/换一个模型。）"
                msg["pending"] = False
                msg["meta"]["latency_ms"] = int((time.perf_counter() - started) * 1000)
                msg["meta"]["first_token_ms"] = first_delta_ms
                msg["meta"]["mock"] = self.mock
                msg["meta"]["rules_guard"] = list(rule_issues)
                msg["meta"]["empty_visible"] = (not bool(full)) and not circus_plan.silent
                if completion_budget is not None:
                    msg["meta"]["max_tokens_sent"] = completion_budget
                    msg["meta"]["reasoning_reserve"] = reasoning_reserved
            total_ms = int((time.perf_counter() - started) * 1000)
            if (
                kind == "reply" and full and not circus_plan.silent
                and generation == self._generation and not self._closing
            ):
                reply_completed = True
            if self.mock:
                self._last_api_latency_ms = total_ms
            else:
                self._last_api_latency_ms = total_ms
                self._last_error = None
            if kind == "proactive":
                self._upsert_suggestion(trigger, full[:160] if full else "本轮没有新的建议。", pending=False)
        except asyncio.CancelledError:
            if msg is not None and msg.get("pending"):
                msg["pending"] = False
                msg["interrupted"] = True
                msg["text"] = msg.get("text") or "（已停止当前回答）"
            # Re-raise so task cancellation state is correct, but suppress at caller.
            return
        except LLMError as exc:
            status_ok = False
            self._last_error = str(exc)
            self._generation += 1
            if msg is not None and not msg.get("text"):
                self.messages = [m for m in self.messages if m.get("id") != msg_id]
                self._history_remove(msg_id)
                msg = None
            elif msg is not None:
                msg["pending"] = False
                msg["interrupted"] = True
            err_notice = {
                "id": uuid.uuid4().hex[:12], "role": "system", "kind": "alert",
                "text": f"AI 接口调用失败：{exc}", "created_at": time.time(), "gear": self._gear(),
                "meta": {"trigger": None, "latency_ms": None},
            }
            self.messages.append(err_notice)
            self._history_append(err_notice)
            if kind == "proactive":
                self._upsert_suggestion(trigger, f"本次分析未完成：{exc}", pending=False)
            self._trim_messages()
        except Exception as exc:  # noqa: BLE001
            status_ok = False
            self._last_error = f"回答生成异常：{type(exc).__name__}: {exc}"
            if msg is not None and msg.get("pending"):
                msg["pending"] = False
                msg["interrupted"] = True
            err_notice = {
                "id": uuid.uuid4().hex[:12], "role": "system", "kind": "alert",
                "text": f"回答生成遇到异常：{type(exc).__name__}。可重试或在设置中测试 API。",
                "created_at": time.time(), "gear": self._gear(), "meta": {"trigger": None, "latency_ms": None},
            }
            self.messages.append(err_notice)
            self._history_append(err_notice)
        finally:
            self._circus_holding_speech = False
            self._history_sync(msg, force=True)
            if self._current_task is task:
                preserved_user_message_id = self._active_user_message_id if followup_request else None
                self._current_task = None
                self._active_message_id = None
                self._active_kind = None
                self._active_trigger_id = None
                self._active_trigger_phase = None
                self._active_is_direct = False
                self._active_user_message_id = None
                self._thinking = False
                if reply_completed and not self.ai_paused() and not self._closing:
                    # A completed driver reply owns the radio. The next fixed
                    # script within this turn's tail becomes a spoken follow-up.
                    self._reply_continuation_due = True
                    self._reply_continuation_at = time.time()
                    for pending in self._direct_pending:
                        pending["t"] = time.time()
                if followup_request and not self.ai_paused() and not self._closing:
                    self._active_user_message_id = preserved_user_message_id
                    try:
                        asyncio.create_task(
                            self._start_generation(**followup_request),
                            name=f"gridmind-control-followup-{generation}",
                        )
                    except Exception as exc:  # noqa: BLE001
                        LOG.exception("Could not start control follow-up turn: %s", exc)
                        self._active_user_message_id = None
                self.request_broadcast()

    def _enqueue_speech(self, pieces: list[str], generation: int) -> None:
        if not pieces or not self.config.get("tts_enabled"):
            return
        if self.audio is None or not hasattr(self.audio, "enqueue_speech"):
            return
        for piece in pieces:
            try:
                self.audio.enqueue_speech(piece, generation)
            except Exception:
                pass

    def _reveal_late_message(self, msg_id: str) -> None:
        """Release a previously swallowed answer into the visible transcript."""
        for m in self.messages:
            if m.get("id") == msg_id and m.get("hidden_from_player"):
                m["hidden_from_player"] = False
                m["meta"]["late_replay_released"] = True
                self.request_broadcast()
                return

    def _reset_circus(self) -> None:
        self._circus.reset()
        self._circus_holding_speech = False
        self.messages = [m for m in self.messages if not m.get("hidden_from_player")]

    async def _mock_stream(self, *, kind: str, trigger: dict[str, Any] | None, user_text: str | None):
        """Deterministic local smoke/demo responder. Always labelled as simulated."""
        now = time.time()
        snap = self.state.snapshot(now)
        styled_mock = mock_style_reply(
            self.config.get("dialogue_style"), kind=kind, trigger=trigger, user_text=user_text, snap=snap,
        )
        if styled_mock is not None:
            for i in range(0, len(styled_mock), 9):
                await asyncio.sleep(0.018)
                yield styled_mock[i:i + 9]
            return
        t = snap.get("telemetry", {}) if snap else {}
        gear = self._gear()
        mode = (snap.get("session") or {}).get("mode", "unknown")
        phase = (snap.get("player") or {}).get("lap_phase_label", "未知")
        tyre = t.get("tyre") or "未知轮胎"
        fuel_surplus = t.get("fuel_surplus_laps")
        fuel_available = t.get("fuel_laps_available")
        fuel_remaining = t.get("fuel_laps_remaining")
        if not snap.get("live"):
            text = "演示模式：目前还没有收到遥测。请确认 F1 25 已开启 2025 格式的 UDP 输出；真实回答需要你在设置中填入 OpenAI 兼容的 API。"
        elif kind == "proactive" and mode in {"qualifying", "time_trial", "practice"}:
            label = (trigger or {}).get("label", "单圈更新")
            if "出场圈" in label:
                text = (f"演示模式：{label}。出场圈是准备圈，不是飞驰圈，不用按飞驰圈去推；按计划把{tyre}和后刹准备好，下一段直道前注意留出交通空隙。")
            elif "刷新" in label or "最快" in label:
                text = f"演示模式：{label}。这一段单圈成立，重点关注还能再抠的计时段；下一轮出场保持刹车和胎温，别为了补一个弯把整圈弄脏。"
            else:
                text = f"演示模式：{label}。按当前{phase}状态只处理与单圈表现和准备有关的信息，不谈正赛策略。"
        elif mode in {"qualifying", "time_trial", "practice"} and kind != "proactive":
            q = (user_text or "").strip()
            if mode in {"qualifying", "time_trial"}:
                if phase == "出场圈":
                    text = f"演示模式：现在是排位出场圈，不是飞驰圈，{tyre}按准备节奏处理，不用全力推；到飞驰圈再谈分段推进。"
                elif phase == "飞驰圈":
                    text = f"演示模式：当前是飞驰圈，{tyre}已跑 {t.get('tyre_age') if t.get('tyre_age') is not None else '?'} 圈；专注当前圈的时间和下一计时段，别被其他信息分散。"
                elif phase == "回场圈":
                    text = "演示模式：当前是回场圈，按冷却节奏处理，同时确认下一轮出场计划即可。"
                else:
                    text = f"演示模式：当前为排位赛/计时赛（圈种：{phase}），只谈单圈准备与分段；不套用正赛进站、省油或名次损失。"
            else:
                text = f"演示模式：当前是练习赛，圈种为{phase}。只按这轮练习/测试项目和单圈准备来给提醒，不谈正赛策略。"
        elif kind == "proactive":
            label = (trigger or {}).get("label", "赛况更新")
            lap = t.get("lap") or 0
            pos = t.get("position") or 0
            tyre = t.get("tyre") or "未知轮胎"
            age = t.get("tyre_age") if t.get("tyre_age") is not None else "?"
            advice = "先确认这一信息与当前圈速、差距和进站窗口是否一致，再决定是否立即行动。"
            low = label + str((trigger or {}).get("detail", ""))
            gb, ga = t.get("gap_behind_s"), t.get("gap_ahead_s")
            around = f"前车约 {ga:.2f} 秒、后车约 {gb:.2f} 秒，" if gb is not None and ga is not None else "按当前前后差距，"
            traffic = (around + "现在进站大概会掉进后方 1 到 3 台车的车阵附近，出站第一圈大概率要跟慢车或冷胎缠斗，后车如果离得近还有被反超的风险。")
            if "策略" in label:
                advice = (traffic + "我更倾向先确认出站窗口足够干净；如果能接受落在后车前面一点点，就趁现在进站尝试 undercut，否则再等一圈拉开后车。")
            elif any(k in low for k in ("安全车", "VSC", "虚拟")):
                advice = "在维修区开放的前提下，安全车或 VSC 期间进站的时间损失通常更小，是换胎窗口。但出站后大概会落进后方车阵里，冷胎第一圈可能被慢车挡一下；如果外面已经有车在排队，我更倾向稳妥等下一轮机会，别为了抢进站把位置丢回去。"
            elif any(k in low for k in ("轮胎", "起泡")):
                advice = "轮胎已进入需要管理的区间。先减少滑动和长距离重刹，留意圈速衰减；如果接近进站窗口或磨损继续快速上升，就安排进站。但也要看出站交通：" + traffic
            elif "燃油" in low:
                if fuel_surplus is not None:
                    advice = (f"正赛 MFD 显示的完赛后燃油富余偏低（{fuel_surplus:+.1f} 圈）。优先使用稀混合并减少无效的全油门滑动；"
                              "若仍不足以完赛，调整驾驶节奏与目标，把能省下的油稳出来。")
                else:
                    advice = "燃油可用圈数偏紧，优先使用稀混合并减少无效的全油门滑动；若仍不足以完赛，调整驾驶节奏与目标。"
            elif any(k in low for k in ("策略", "进站窗口", "出站", "交通")):
                gb, ga = t.get("gap_behind_s"), t.get("gap_ahead_s")
                around = ""
                if gb is not None and ga is not None:
                    around = f"现在前车约 {ga:.2f} 秒、后车约 {gb:.2f} 秒，"
                advice = (around + "按常规停站损失估算，这会儿进站大概会掉进后方 1 到 3 台车的车阵附近，出站第一圈大概率要跟慢车或冷胎缠斗，后车如果离得近还有被反超的风险。"
                          "我更倾向先确认出站窗口足够干净；如果能接受落在后车前面一点点，就趁现在进站尝试 undercut，否则再等一圈拉开后车。")
            elif any(k in low for k in ("碰撞", "损伤", "动力单元", "故障")):
                advice = "先确认赛车仍可安全驾驶并留意操控变化。若损伤影响平衡或可靠性，考虑尽早进站检查或更换部件；不过" + around + "现在进站大概会掉进后方 1 到 3 台车的车阵，冷胎第一圈可能被挡，得权衡修车和丢位置的风险。"
            elif any(k in low for k in ("进站", "停站", "出站")):
                advice = "停站执行已经发生。现在最重要的是轮胎升温、出站后与前后的净差距，以及能否用新胎窗口完成 undercut 或防守。"
            elif any(k in low for k in ("处罚", "罚时", "警告")):
                advice = "留意处罚是否需要在进站中执行，并相应调整停站计划；后续驾驶给赛道边界留出余量。"
            else:
                advice = "继续按当前节奏推进；先盯住轮胎衰减和与前车的差距变化，不要为了单圈而牺牲整段比赛。"
            if gear == "concise":
                text = f"演示模式：{label}。{advice.split('；')[0]}。"
            elif gear == "standard":
                text = f"演示模式：{label}。{advice}当前第 {lap} 圈，位置 P{pos}。"
            else:
                if fuel_surplus is not None:
                    fuel_note = f"，正赛燃油在跑完全程后富余 {fuel_surplus:+.1f} 圈"
                elif fuel_available is not None:
                    fuel_note = f"，MFD 显示剩余燃油还能跑 {fuel_available:.1f} 圈"
                else:
                    fuel_note = ""
                extra = f"你的 {tyre} 已使用 {age} 圈{fuel_note}。"
                text = f"演示模式：{label}。{extra}{advice}先观察接下来一圈的圈速和差距变化，再做最终决定；这是本地演示建议，不是真实大模型分析。"
        else:
            q = (user_text or "").strip()
            if any(k in q for k in ("燃油", "省油", "油耗")):
                kg_txt = t.get("fuel_kg") if t.get("fuel_kg") is not None else "未知"
                if mode == "race":
                    if fuel_surplus is None:
                        text = f"演示模式：当前油箱约 {kg_txt} kg，但正赛燃油富余额不可用，不能把它当余量极少来猜；先按当前驾驶节奏推进。"
                    elif fuel_surplus >= 0.4:
                        text = (f"演示模式：当前油箱约 {kg_txt} kg。正赛 MFD 显示完赛后燃油富余 {fuel_surplus:+.1f} 圈，"
                                f"这是富余额不是总剩余圈数；按当前油量预计还能跑约 {fuel_available if fuel_available is not None else '未知'} 圈，余量健康，正常跑即可，不需要刻意省油。")
                    else:
                        text = (f"演示模式：当前油箱约 {kg_txt} kg。正赛 MFD 显示完赛后燃油富余 {fuel_surplus:+.1f} 圈（负数为缺口），"
                                "余量偏紧；优先用稀混合、滑行并减少无效全油门来省油，同时相应收紧节奏和完赛目标。")
                elif fuel_remaining is not None:
                    text = (f"演示模式：当前油箱约 {kg_txt} kg。排位/练习模式 MFD 显示剩余燃油还能跑 {fuel_remaining:.1f} 圈，"
                            "这是当前阶段的剩余可跑圈数，按本次出场规划即可，不套用正赛省油策略。")
                else:
                    text = f"演示模式：当前油箱约 {kg_txt} kg，MFD 剩余可跑圈数不可用。"
            elif any(k in q for k in ("轮胎", "胎", "抓地", "磨损")):
                text = f"演示模式：当前{t.get('tyre') or '未知轮胎'}，胎龄 {t.get('tyre_age') if t.get('tyre_age') is not None else '?'} 圈，最大磨损约 {t.get('tyre_wear_pct') if t.get('tyre_wear_pct') is not None else '?'}%。先管理滑动与重刹；若胎耗继续快速上升且已到进站窗口，优先考虑进站。"
            elif any(k in q for k in ("出站", "交通")):
                ga, gb = t.get("gap_ahead_s"), t.get("gap_behind_s")
                ahead = f"距前车差不多 {ga:.2f} 秒" if ga is not None else "与前车差距大概在常规区间"
                behind = f"后车大概在你身后 {gb:.2f} 秒" if gb is not None else "后车距离不详"
                text = (f"演示模式：按现在 P{t.get('position') or '?'}、{ahead}、{behind} 来看，现在进站大概率会出到后方 1 到 3 台车附近，可能落到慢车或正在缠斗的车阵里；"
                        "出站第一圈冷胎阶段大概率不容易马上超车，后车如果离得近也有可能反超。我更倾向等到后车拉开到安全余量，或者前车刚进站、出站窗口更干净时再进；"
                        "如果你觉得这套轮胎已经撑不住，那现在就进，出站后先稳住轮胎温度，别急着硬超。")
            elif any(k in q for k in ("进站", "策略", "undercut", "overcut", "该不该")):
                gb = t.get("gap_behind_s")
                traffic = f"后车距你约 {gb:.2f} 秒，按常规停站损失推算，现在进站大概率会在它前面一点或落到附近车阵，冷胎第一圈可能被追近；" if gb is not None else "出站大概率会掉到后方车阵附近，冷胎第一圈可能被挡住；"
                text = f"演示模式：你现在 P{t.get('position') or '?'}，第 {t.get('lap') or '?'} 圈，距前车 {t.get('gap_ahead_s') if t.get('gap_ahead_s') is not None else '未知'} 秒，{t.get('tyre') or '未知轮胎'} 已跑 {t.get('tyre_age') if t.get('tyre_age') is not None else '?'} 圈。{traffic}如果接下来还要再进一次，提前备好与已用配方不同的干胎；现在就进的话，趁窗口合适换胎尝试 undercut，如果出站窗口不干净，我倾向再等一圈。"
            else:
                text = f"演示模式已收到你的话：“{q[:80]}”。当前 P{t.get('position') or '?'}、第 {t.get('lap') or '?'} 圈、{t.get('tyre') or '未知轮胎'}。这是本地演示回复；配置真实 API 后会由大模型结合完整遥测回答。"
            if gear == "detailed":
                text += " 我会同时观察接下来一圈的轮胎衰减、与前车差距和天气变化，再给出更具体的分支建议。"
        # Stream in small pieces to exercise the same incremental/TTS path as a real API.
        for i in range(0, len(text), 9):
            await asyncio.sleep(0.018)
            yield text[i:i + 9]

    # --------------------------------------------------------------- tests/actions
    async def test_api(self) -> dict[str, Any]:
        if self.ai_paused():
            return {"ok": False, "message": "AI 当前已暂停，未发起任何 API 请求。请先点击顶部「恢复 AI」再测试连接。"}
        if self.mock:
            await asyncio.sleep(0.05)
            return {"ok": True, "message": "模拟模式连接正常（未请求真实模型）"}
        if not self.api_ready():
            return {"ok": False, "message": "请先填写 Base URL、模型名与 API Key 并保存。"}
        started = time.perf_counter()
        try:
            client = OpenAICompatClient(self._llm_settings())
            reply = await client.complete(CONNECTION_PROBE, max_tokens=12, temperature=0.0)
            ms = int((time.perf_counter() - started) * 1000)
            self._last_error = None
            self._last_api_latency_ms = ms
            self.request_broadcast()
            return {"ok": True, "message": f"连接成功 · {_provider_label(self._llm_settings().base_url)} · {self._llm_settings().model} · {ms} ms", "latency_ms": ms, "reply": reply[:80]}
        except LLMError as exc:
            self._last_error = str(exc)
            self.request_broadcast()
            return {"ok": False, "message": f"连接失败：{exc}"}
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self.request_broadcast()
            return {"ok": False, "message": f"连接失败：{self._last_error}"}

    async def test_tts(self) -> dict[str, Any]:
        if self.audio is None or not hasattr(self.audio, "preview_tts"):
            return {"ok": False, "message": "语音输出引擎尚未启动"}
        result = self.audio.preview_tts("无线电检查，工程师在线。")
        if isinstance(result, Awaitable):
            result = await result
        return result if isinstance(result, dict) else {"ok": True, "message": "已提交试听"}

    async def _run_gp_clip_generation(
        self,
        *,
        generation: int,
        msg_id: str,
        kind: str,
        trigger: dict[str, Any] | None,
        user_text: str | None,
        msg: dict[str, Any] | None,
        started: float,
        style_id: str = "gp_audio_replay",
    ) -> None:
        """AI understands race context, selects 1-3 fixed GP voice clips and plays them.

        Screen text is shown for reference only and is never sent to TTS, so the
        Chinese explanation never overlaps the real GP voice.
        """
        if self.ai_paused():
            return
        pack_id = radio_voice.pack_id_for_style(style_id)
        voice = radio_voice.PackAdapter(pack_id) if pack_id else gp_voice
        pack_label = str(voice.load_pack().get("engineer_label") or "GP") if pack_id else "GP"
        snap = self.state.snapshot()
        gear = self._gear()
        context_str = build_race_context(snap, gear=gear, trigger=trigger)
        history: list[dict[str, str]] = []
        for m in self.messages:
            if m.get("id") == msg_id:
                continue
            if m.get("role") in {"user", "assistant"} and m.get("text") and not m.get("pending"):
                history.append({"role": m["role"], "content": str(m["text"])[:500]})
        self._thinking = True
        self.request_broadcast()

        ids: list[str] = []
        intent_zh = ""
        source = "ai"
        fallback_note = ""
        if self.mock:
            ids = voice.local_select(user_text or "", trigger, snap, max_clips=2)
            intent_zh = "演示模式 · 本地规则为你选段（未调用大模型）"
            source = "local_mock"
        elif self.api_ready():
            try:
                sel_msgs = voice.build_selection_messages(context_str, user_text, trigger, history)
                client = OpenAICompatClient(self._llm_settings())
                raw = await client.complete(sel_msgs, max_tokens=320, temperature=0.2)
                ids, intent_zh = voice.parse_ai_clip_selection(raw, max_clips=3)
            except Exception as exc:  # noqa: BLE001
                ids = voice.local_select(user_text or "", trigger, snap, max_clips=2)
                source = "local_fallback"
                fallback_note = f"{type(exc).__name__}: {str(exc)[:80]}"
                intent_zh = f"模型选段暂不可用，已自动按本地场景规则匹配 {pack_label} 原声"
        else:
            ids = voice.local_select(user_text or "", trigger, snap, max_clips=2)
            intent_zh = "未配置模型 API · 本地规则选段"
            source = "local_no_api"

        if generation != self._generation or self._closing:
            return
        briefs = [b for b in (voice.public_clip_brief(cid) for cid in ids) if b is not None]
        if not briefs:
            if msg is not None:
                msg["pending"] = False
                asset = f"{pack_id}_voice" if pack_id else "gp_voice"
                msg["text"] = f"（内置 {pack_label} 原声包为空，无法播放原声；请检查 pitwall/assets/{asset}。）"
            self._thinking = False
            self.request_broadcast()
            return

        try:
            wav_bytes, dur_s, played_ids = voice.build_combined_wav([b["id"] for b in briefs], max_clips=3)
            briefs = [b for b in (voice.public_clip_brief(cid) for cid in played_ids) if b is not None]
        except Exception as exc:  # noqa: BLE001
            if msg is not None:
                msg["pending"] = False
                msg["text"] = f"（原声片段读取失败：{exc}）"
            self._thinking = False
            self.request_broadcast()
            return

        played = False
        play_note = ""
        if self.audio is not None and hasattr(self.audio, "play_clip_wav"):
            try:
                res = self.audio.play_clip_wav(wav_bytes, token=generation)
                played = bool(isinstance(res, dict) and res.get("ok"))
                if not played and isinstance(res, dict):
                    play_note = str(res.get("message") or "")
            except Exception as exc:  # noqa: BLE001
                play_note = str(exc)[:80]
        else:
            play_note = "当前环境未连接扬声器音频引擎"

        header_map = {
            "ai": f"{pack_label} 原声选段 · AI 理解选段",
            "local_mock": "演示选段",
            "local_no_api": f"{pack_label} 原声选段",
            "local_fallback": f"{pack_label} 原声选段（本地兜底）",
        }
        head = header_map.get(source, f"{pack_label} 原声选段")
        lines = [f"{head} · {intent_zh or f'按当前场上需求匹配 {pack_label} 原声'}"]
        lines.append(f"已选 {len(briefs)} 段 {pack_label} 真实原声（连续播放约 {dur_s:.1f} 秒）：")
        for i, b in enumerate(briefs, 1):
            lines.append(f"{i}. “{b['text_en']}” — {b['zh_summary']}")
        if not played:
            lines.append(f"（提示：本轮未在扬声器播出——{play_note or '音频引擎不可用'}；接入音频引擎后可点下方「重播原声」。）")
        full_text = "\n".join(lines)
        first_ms = int((time.perf_counter() - started) * 1000)
        total_ms = int((time.perf_counter() - started) * 1000)
        self._thinking = False
        self._last_api_latency_ms = total_ms
        if source == "ai" or self.mock:
            self._last_error = None
        if msg is not None and generation == self._generation:
            msg["text"] = full_text
            msg["pending"] = False
            meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
            meta.update({
                "latency_ms": total_ms,
                "first_token_ms": first_ms,
                "mock": self.mock,
                "rules_guard": [],
                "empty_visible": False,
                "gp_clip_ids": [b["id"] for b in briefs],
                "gp_clips": briefs,
                "clip_engineer_label": pack_label,
                "clip_played": played,
                "selection_source": source,
                "dialogue_style": style_id,
            })
            msg["meta"] = meta
        if kind == "proactive":
            self._upsert_suggestion(trigger, f"{intent_zh or f'{pack_label} 原声建议'}（{' / '.join(b['text_en'] for b in briefs[:2])}）", pending=False)
        self.request_broadcast()

    async def replay_gp_clips(self, clip_ids: list[str], style_id: str = "gp_audio_replay") -> dict[str, Any]:
        ids = [str(x) for x in (clip_ids or []) if str(x).strip()][:5]
        if not ids:
            return {"ok": False, "message": "没有指定要重播的原声片段"}
        pack_id = radio_voice.pack_id_for_style(style_id)
        voice = radio_voice.PackAdapter(pack_id) if pack_id else gp_voice
        pack_label = str(voice.load_pack().get("engineer_label") or "GP") if pack_id else "GP"
        try:
            wav_bytes, dur_s, valid_ids = voice.build_combined_wav(ids, max_clips=5)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"原声读取失败：{exc}"}
        if self.audio is None or not hasattr(self.audio, "play_clip_wav"):
            return {"ok": False, "message": "音频引擎未启动，无法播放原声"}
        res = self.audio.play_clip_wav(wav_bytes, token=self._generation)
        if isinstance(res, dict) and res.get("ok"):
            return {"ok": True, "message": f"正在重播 {len(valid_ids)} 段 {pack_label} 原声（约 {dur_s:.1f} 秒）"}
        return res if isinstance(res, dict) else {"ok": False, "message": "原声播放失败"}

    async def preview_style_tts(self, style_id: str, text: str | None = None) -> dict[str, Any]:
        st = get_style(style_id)
        if st.kind == "gp_audio_replay":
            if st.id == "gp_audio_replay":
                demos = ["box_understood", "push_free_now"]
            else:
                backend = radio_voice.PackAdapter(str(st.voice_pack_id))
                demos = [str(c["id"]) for c in backend.load_pack()["clips"][:2]]
            return await self.replay_gp_clips(demos, style_id=st.id)
        line = str(text or "").strip()[:120] or st.tts_preview_text or (st.preview_lines[0] if st.preview_lines else "")
        if not line:
            return {"ok": False, "message": "该风格暂无可试听的语音示例"}
        if self.audio is None or not hasattr(self.audio, "preview_tts"):
            return {"ok": False, "message": "语音输出引擎尚未启动，无法试听"}
        try:
            if st.id == "gp_lambiase":
                result = self.audio.preview_tts(line, profile_id="gp_baritone")
            elif st.id == "gp_lambiase_en" or st.id.endswith("_en") or st.id.endswith("_audio_replay"):
                result = self.audio.preview_tts(line, profile_id="male_clear")
            elif st.id == "marcus_mercedes":
                result = self.audio.preview_tts(line, profile_id="marcus_warm")
            elif st.id == "bono_mercedes":
                result = self.audio.preview_tts(line, profile_id="bono_warm")
            elif st.id == "adami_ferrari":
                result = self.audio.preview_tts(line, profile_id="adami_steady")
            elif st.id == "bozzi_ferrari":
                result = self.audio.preview_tts(line, profile_id="bozzi_clear")
            elif st.id == "santi_ferrari":
                result = self.audio.preview_tts(line, profile_id="santi_steady")
            elif st.id == "will_joseph":
                result = self.audio.preview_tts(line, profile_id="will_bright")
            elif st.id == "tom_stallard":
                result = self.audio.preview_tts(line, profile_id="tom_calm")
            else:
                result = self.audio.preview_tts(line)
        except TypeError:
            result = self.audio.preview_tts(line)
        if isinstance(result, Awaitable):
            result = await result
        out = result if isinstance(result, dict) else {"ok": True, "message": "已提交试听"}
        out = dict(out)
        out["text"] = line
        return out

    async def preview_style_trial(self, style_id: str, scenario: str | None = None) -> dict[str, Any]:
        """Stateless one-off style preview: never touches live chat history or TTS."""
        if self.ai_paused():
            return {"ok": False, "message": "AI 当前已暂停，风格试跑（含模型/原声选段）不可用。请先点击主界面顶部「恢复 AI」。"}
        st = get_style(style_id)
        if st.kind == "gp_audio_replay":
            return await self._trial_gp_clip_selection(st.id, scenario)
        scenario_text = " ".join(str(scenario or "").split())[:300].strip()
        if not scenario_text:
            scenario_text = "正赛第 22 圈，你在 P4，medium 胎已跑 18 圈、抓地明显下降，后车距你 1.1 秒，出站窗口还未完全确认。"
        sys_prompt = str(self.config.get("system_prompt") or DEFAULT_SYSTEM_PROMPT)
        style_block = build_style_block(st.id, user_text=scenario_text, gear="standard")
        if self.mock or st.id == "default" and self.mock:
            sample = st.sample_dialogues[0]["engineer"] if st.sample_dialogues else (st.preview_lines[0] if st.preview_lines else "收到。")
            return {"ok": True, "simulated": True, "text": sample, "message": "演示模式：返回内置风格示例，未调用真实模型。"}
        if not self.api_ready():
            return {"ok": False, "message": "尚未配置模型 API。可先点「语音试听」听示例，或在「设置 → AI 模型」填写 Key 后再试跑。"}
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "system", "content": RULES_KNOWLEDGE_2025 + "\n\n【风格试跑专用虚拟场景】以下是界面上的风格测试题，不是真实比赛遥测，不要引用任何当前遥测数值。\n虚拟场景：" + scenario_text},
        ]
        if style_block:
            messages.append({"role": "system", "content": style_block})
        messages.append({"role": "user", "content": "请只用你当前的说话风格，给出这段无线电里你会对车手说的话。"})
        settings = self._llm_settings()
        client = OpenAICompatClient(settings)
        max_tokens = min(int(settings.max_tokens), 240)
        try:
            raw = await client.complete(messages, max_tokens=max_tokens, temperature=settings.temperature)
        except LLMError as exc:
            return {"ok": False, "message": f"试跑失败：{exc}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"试跑失败：{type(exc).__name__}: {exc}"}
        safe_parts: list[str] = []
        issues: list[str] = []
        trial_language = style_output_language(st.id)
        for piece in _pop_speakable(raw, flush=True)[0]:
            safe_piece, found = sanitize_response(piece, language=trial_language)
            issues.extend(i for i in found if i not in issues)
            if safe_piece:
                safe_parts.append(redact_original_driver_names(safe_piece, st.id))
        return {
            "ok": bool(safe_parts), "simulated": False,
            "text": " ".join(safe_parts) or "（模型没有返回可用内容，请降低思考档位或重试。）",
            "guard_issues": issues,
            "message": "真实模型试跑完成（未写入实时对话记录）。" if safe_parts else "模型输出为空。",
        }

    async def _trial_gp_clip_selection(self, style_id: str, scenario: str | None) -> dict[str, Any]:
        if self.ai_paused():
            return {"ok": False, "message": "AI 当前已暂停，未运行原声选段。请先点击主界面顶部「恢复 AI」。"}
        pack_id = radio_voice.pack_id_for_style(style_id)
        voice = radio_voice.PackAdapter(pack_id) if pack_id else gp_voice
        pack_label = str(voice.load_pack().get("engineer_label") or "GP") if pack_id else "GP"
        sc = " ".join(str(scenario or "").split())[:300].strip() or "正赛第 22 圈，车手问现在要不要进站抢 undercut。"
        source = "local"
        note = "演示模式：本地规则选段（未调用模型）。"
        ids: list[str] = []
        if not self.mock and self.api_ready():
            try:
                msgs = voice.build_selection_messages("（页面风格试跑虚拟场景，非当前真实遥测）", sc, None, [])
                client = OpenAICompatClient(self._llm_settings())
                raw = await client.complete(msgs, max_tokens=300, temperature=0.2)
                ids, _intent = voice.parse_ai_clip_selection(raw, max_clips=3)
                source = "ai"
                note = f"真实模型已选出以下固定 {pack_label} 原声（点击试听真实原声）："
            except Exception as exc:  # noqa: BLE001
                ids = []
                note = f"模型选段失败（{type(exc).__name__}），已用本地规则选段："
        if not ids:
            ids = voice.local_select(sc, None, None, max_clips=2)
            if source != "ai" and self.mock:
                note = "演示模式：本地规则选段（未调用模型）。"
        pack = voice.load_pack()
        clips_info = []
        for cid in ids:
            c = pack["by_id"].get(cid)
            if c:
                clips_info.append({
                    "id": cid,
                    "duration_s": c.get("duration_s"),
                    "text_en": c.get("text_en", ""),
                    "zh_summary": c.get("zh_summary", ""),
                    "audio_url": f"/api/gp-voice/audio/{cid}?style_id={style_id}",
                })
        if not clips_info:
            return {"ok": False, "message": f"固定 {pack_label} 原声包不可用"}
        text = "；".join(f"“{c['text_en']}”" for c in clips_info)
        return {
            "ok": True, "simulated": source != "ai", "selection_source": source,
            "text": text, "clips": clips_info, "message": note,
        }

    async def play_chime_preview(self, kind: str = "open") -> dict[str, Any]:
        if self.audio is None or not hasattr(self.audio, "preview_chime"):
            return {"ok": False, "message": "音频引擎尚未启动"}
        result = self.audio.preview_chime(kind)
        if isinstance(result, Awaitable):
            result = await result
        return result if isinstance(result, dict) else {"ok": True, "message": "已播放无线电提示音"}

    async def clear_chat(self) -> None:
        await self._cancel_generation(reason="clear")
        self._reply_continuation_due = False
        self._strategy_save_announce_pending = False
        if self.history_store is not None:
            try:
                self.history_store.rotate_for_reset()
                active = self.history_store.snapshot_active()
                self._history_active_id = str(active.get("id")) if isinstance(active, dict) and active.get("id") else None
            except Exception:
                LOG.exception("重置对话时归档历史失败")
        self._reset_circus()
        self._pending_triggers.clear()
        self._direct_pending.clear()
        self.suggestions.clear()
        self.events.clear()
        self._seed_messages()
        self._last_error = None
        self.request_broadcast()

    async def switch_career_context(self, driver_name: str) -> None:
        """Start a clean live-radio thread when the selected driver changes."""
        await self._cancel_generation(reason="career_switch")
        self._reply_continuation_due = False
        self._strategy_save_announce_pending = False
        if self.history_store is not None:
            try:
                self.history_store.rotate_for_reset()
                active = self.history_store.snapshot_active()
                self._history_active_id = str(active.get("id")) if isinstance(active, dict) and active.get("id") else None
            except Exception:
                LOG.exception("切换车手时归档历史失败")
        self._reset_circus()
        self.suggestions.clear()
        self._pending_triggers.clear()
        self._direct_pending.clear()
        self._seed_messages()
        self.messages[0]["text"] = f"已切换到车手「{driver_name}」的生涯档案。后续对话只读取该车手的历史记忆；实时遥测仍来自当前 F1 25 会话。"
        self.request_broadcast()

    def set_gear(self, gear: str) -> bool:
        if gear not in GEAR_CONFIG:
            return False
        self.config.update({"gear": gear})
        self.request_broadcast()
        return True

    # --------------------------------------------------------------- UI snapshot
    def ui_state(self) -> dict[str, Any]:
        now = time.time()
        snap = self.state.snapshot(now)
        audio = self._audio_status()
        gear = self._gear()
        gear_cfg = GEAR_CONFIG[gear]
        streaming_speaking = bool(self._active_kind and not self._thinking and not self._circus_holding_speech)
        speaking = bool(audio.get("speaking")) or streaming_speaking
        listening = bool(self._listening or audio.get("listening"))
        if listening:
            radio_state = "listening"
        elif self._transcribing:
            radio_state = "transcribing"
        elif self._thinking or self._circus_holding_speech:
            radio_state = "thinking"
        elif speaking:
            radio_state = "speaking"
        elif self._last_error and not self.api_ready():
            radio_state = "error"
        else:
            radio_state = "idle"
        paused = self.ai_paused()
        raw_ready = self.api_ready()
        ready = raw_ready and not paused
        if paused:
            ai_status = "已暂停"
        elif self.mock:
            ai_status = "演示模式"
        elif not raw_ready:
            ai_status = "未配置 API"
        elif self._last_error:
            ai_status = "接口异常"
        else:
            ai_status = "已就绪"
        conn = self._udp_info
        data_age = snap.get("data_age_s")
        session_uid = snap.get("session_uid")
        devices = self._devices()
        public = self.config.public(include_devices=True, devices=devices)
        # In simulation mode the receiver injects the demo feed; telemetry_live is by real age.
        return {
            "app": {
                "name": "GRIDMIND", "version": __version__,
                "demo_mode": bool(self.mock or self.config.get("simulation_mode")),
                "overlay": bool(self.config.get("overlay_mode")),
            },
            "connection": {
                "udp_listening": bool(conn.get("udp_listening")),
                "udp_host": conn.get("udp_host", self.config.get("udp_host")),
                "udp_port": conn.get("udp_port", self.config.get("udp_port")),
                "telemetry_live": bool(snap.get("live") and not snap.get("stale")),
                "last_packet_ms_ago": int(data_age * 1000) if data_age is not None else None,
                "session_uid": session_uid,
                "packets_received": conn.get("packets_received", 0),
                "packets_invalid": conn.get("packets_invalid", 0),
                "packet_hz": conn.get("packet_hz", 0.0),
                "session_type": snap.get("session", {}).get("type", "等待遥测") if snap.get("live") else "等待遥测",
                "simulated": bool(self.config.get("simulation_mode")),
            },
            "telemetry": snap.get("telemetry", {}),
            "radio": {
                "mode": self.config.get("mic_mode"), "ptt_key": self.config.get("ptt_key"),
                "ptt_gamepad_button": audio.get("ptt_gamepad_button", self.config.get("ptt_gamepad_button") or ""),
                "ptt_gamepad_label": audio.get("ptt_gamepad_label", "未绑定"),
                "gamepad": audio.get("gamepad", {"available": False, "connected": False}),
                "state": radio_state, "engine_state": audio.get("engine_state", "offline"),
                "listening": listening, "speaking": speaking, "thinking": bool(self._thinking or self._transcribing or self._circus_holding_speech),
                "level": float(audio.get("level", 0.0) or 0.0),
                "mic_available": bool(audio.get("mic_available", False)), "mic_error": audio.get("mic_error"),
                "tts_available": bool(audio.get("tts_available", False)),
                "asr_available": bool(audio.get("asr_available", False)),
                "last_transcript": audio.get("last_transcript"),
                "partial_transcript": audio.get("partial_transcript"),
                "echo_guard": True, "ptt_active": bool(self._ptt_active),
                "radio_cue_playing": bool(audio.get("cue_playing", False)),
            },
            "ai": {
                "ready": ready, "api_ready": raw_ready, "paused": paused, "status": ai_status, "gear": gear, "gear_label": gear_cfg["label"],
                "model": self.config.get("llm_model"), "base_url": self.config.get("llm_base_url"),
                "provider_label": _provider_label(str(self.config.get("llm_base_url") or "")),
                "last_error": self._last_error, "proactive": bool(self.config.get("proactive_enabled")),
                "mock": self.mock, "last_latency_ms": self._last_api_latency_ms,
                "dialogue_style": normalize_style_id(self.config.get("dialogue_style")),
                "dialogue_style_label": get_style(self.config.get("dialogue_style")).short_label,
            },
            "messages": [
                dict(m, meta=dict(m.get("meta") or {}))
                for m in self.messages if not m.get("hidden_from_player")
            ],
            "suggestions": list(self.suggestions),
            "events": list(self.events),
            "settings": public,
            "default_prompt": DEFAULT_SYSTEM_PROMPT,
            "server_time": now,
        }
