"""Bounded, non-agent hidden control directives emitted by the model.

The only accepted wire format is a single ASCII marker containing one JSON
object::

    [[GMCTL {"action":"set_script","script":"qualifying_sectors","enabled":false}]]

This is deliberately NOT a generic tool-calling loop. The service executes at
most one whitelisted action, returns its real result to the model in a single
bounded follow-up turn, and never exposes the raw marker to UI, TTS or history.
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

CONTROL_PREFIX = "[[GMCTL"
CONTROL_SUFFIX = "]]"

# Whitelisted switches and their persisted Config keys.
SCRIPT_CONFIG_KEYS: dict[str, str] = {
    "qualifying_sectors": "script_qualifying_sectors",
    "q3_order": "script_q3_order",
    "position_drop": "script_position_drop",
}
SCRIPT_LABELS: dict[str, str] = {
    "qualifying_sectors": "排位赛赛段对比播报（S1/S2/S3）",
    "q3_order": "Q3 全员当前排名播报",
    "position_drop": "排位赛名次下降提醒",
}


class ControlProtocolError(ValueError):
    """The raw model response was not a valid hidden control directive."""


def parse_control_text(text: str) -> dict[str, Any]:
    """Parse one marker-only response; syntax errors raise ControlProtocolError."""
    raw = str(text or "").strip()
    if not raw.startswith(CONTROL_PREFIX) or not raw.endswith(CONTROL_SUFFIX):
        raise ControlProtocolError("控制指令必须单独占满整条回复，并使用完整标记")
    body = raw[len(CONTROL_PREFIX):-len(CONTROL_SUFFIX)].strip()
    if not body:
        raise ControlProtocolError("控制指令内容为空")
    try:
        data = json.loads(body)
    except Exception as exc:
        raise ControlProtocolError(f"控制指令不是合法 JSON：{type(exc).__name__}") from exc
    if not isinstance(data, dict):
        raise ControlProtocolError("控制指令必须是 JSON 对象")
    action = data.get("action")
    if not isinstance(action, str) or not action.strip():
        raise ControlProtocolError("控制指令缺少 action")
    return data


async def control_aware_events(stream: AsyncIterator[str], enabled: bool) -> AsyncIterator[tuple[str, str]]:
    """Yield ('text', delta) normally or ('control', raw_marker) for marker-only replies.

    Only a leading exact control prefix can become an executable directive.
    Inline/partial markers in ordinary prose are stripped from the text stream
    as a safety net (they are never executed). Normal prose starts streaming as
    soon as the first buffered characters rule out a directive; only a few
    trailing '[' characters are held to detect a marker split across chunks.
    """
    if not enabled:
        async for delta in stream:
            if delta:
                yield "text", delta
        return
    buffer = ""
    decided = False
    pending = ""
    async for delta in stream:
        if not delta:
            continue
        if not decided:
            buffer += delta
            stripped = buffer.lstrip()
            if not stripped:
                continue
            if stripped.startswith(CONTROL_PREFIX) or CONTROL_PREFIX.startswith(stripped):
                continue
            decided = True
            chunk, buffer = buffer, ""
        else:
            chunk = delta
        pending += chunk
        while pending:
            idx = pending.find(CONTROL_PREFIX)
            if idx >= 0:
                if idx > 0:
                    yield "text", pending[:idx]
                    pending = pending[idx:]
                end = pending.find(CONTROL_SUFFIX, len(CONTROL_PREFIX))
                if end < 0:
                    break  # marker not closed yet: suppress until suffix arrives
                pending = pending[end + len(CONTROL_SUFFIX):]
                continue
            keep = 0
            for k in range(min(len(pending), len(CONTROL_PREFIX) - 1), 0, -1):
                if CONTROL_PREFIX.startswith(pending[-k:]):
                    keep = k
                    break
            if keep:
                safe = pending[:-keep]
                pending = pending[-keep:]
            else:
                safe, pending = pending, ""
            if safe:
                yield "text", safe
            break
    if not decided:
        stripped = buffer.lstrip()
        if stripped.startswith(CONTROL_PREFIX):
            yield "control", buffer
        elif buffer:
            yield "text", buffer
        return
    if pending and not pending.startswith(CONTROL_PREFIX):
        yield "text", pending
