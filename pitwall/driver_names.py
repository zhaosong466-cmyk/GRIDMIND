"""No-name house rule for GRIDMIND radio styles.

Each distilled engineer must never mention the real driver they served in 2025
(or any other real driver). Prompts forbid names explicitly; this module is the
deterministic last line of defence for streamed pieces, mock replies, previews
and packaged-clip metadata.
"""
from __future__ import annotations

import re
from typing import Any

_MAX_RE = re.compile(
    r"(?-i:(?<![A-Za-z0-9])(?:Max(?:ie)?|MAX|Mad Max)(?![A-Za-z0-9])(?:['’]s)?)"
    r"|(?i:Verstappen|维斯塔潘|马克斯|麦克斯|小维斯塔潘)"
)
_GEORGE_RE = re.compile(r"(?<![A-Za-z])Georg(?:e|ie)(?![A-Za-z])(?:['’]s)?|Russell|乔治(?:·拉塞尔)?|拉塞尔|罗素", re.I)
_KIMI_RE = re.compile(r"(?<![A-Za-z])(?:Andrea\s+)?Kimi(?:\s+Antonelli)?(?![A-Za-z])(?:['’]s)?|(?<![A-Za-z])Antonelli(?![A-Za-z])|安东内利|基米(?:·安东内利)?|安德烈亚(?:·基米)?|安德里亚", re.I)
_LEWIS_RE = re.compile(r"(?<![A-Za-z])(?:Lewis(?:\s+Hamilton)?|Hamilton)(?![A-Za-z])(?:['’]s)?|刘易斯(?:·汉密尔顿)?|路易斯(?:·汉密尔顿)?|汉密尔顿", re.I)
_CHARLES_RE = re.compile(r"(?<![A-Za-z])(?:Charles(?:\s+Leclerc)?|Leclerc)(?![A-Za-z])(?:['’]s)?|夏尔(?:·勒克莱尔)?|查尔斯(?:·勒克莱尔)?|勒克莱尔", re.I)
_LANDO_RE = re.compile(r"(?<![A-Za-z])Lando(?:\s+Norris)?(?![A-Za-z])(?:['’]s)?|(?<![A-Za-z])Norris(?![A-Za-z])|兰多(?:·诺里斯)?|诺里斯", re.I)
_OSCAR_RE = re.compile(r"(?-i:(?<![A-Za-z])Oscar(?:\s+Piastri)?(?![A-Za-z])(?:['’]s)?)|(?i:(?<![A-Za-z])Piastri(?![A-Za-z]))|奥斯卡(?:·皮亚斯特里)?|皮亚斯特里", re.I)


def style_family(style_id: Any) -> str:
    sid = str(style_id or "")
    for family, prefixes in (
        ("gp", ("gp_lambiase", "gp_audio_replay")),
        ("marcus", ("marcus_",)),
        ("bono", ("bono_",)),
            ("adami", ("adami_",)),
            ("santi", ("santi_",)),
        ("bozzi", ("bozzi_",)),
        ("will", ("will_",)),
        ("tom", ("tom_",)),
    ):
        if any(sid == p or sid.startswith(p) for p in prefixes):
            return family
    return ""


def is_name_restricted_style(style_id: Any) -> bool:
    return bool(style_family(style_id))


def _pattern(family: str) -> re.Pattern[str] | None:
    return {"gp": _MAX_RE, "marcus": _GEORGE_RE, "bono": _KIMI_RE, "adami": _LEWIS_RE, "santi": _LEWIS_RE, "bozzi": _CHARLES_RE, "will": _LANDO_RE, "tom": _OSCAR_RE}.get(family)


def neutral_address(style_id: Any) -> str:
    family = style_family(style_id)
    if not family:
        return ""
    sid = str(style_id or "")
    # Pure-English styles (including original-voice catalogues) use mate.
    # Chinese-primary radio styles use 伙计, which stays natural after deletion.
    if sid.endswith("_en") or "audio_replay" in sid:
        return "mate"
    return "伙计"


def redact_original_driver_names(text: str, style_id: Any) -> str:
    """Replace any real driver name with a neutral in-style vocative.

    Non-restricted styles (default / original_english) are untouched.
    """
    raw = str(text or "")
    p = _pattern(style_family(style_id))
    if not raw or p is None or not p.search(raw):
        return raw
    replacement = neutral_address(style_id) or "mate"
    out = p.sub(replacement, raw)
    # Tidy doubled separators/vocatives created by a removed leading/trailing name.
    out = re.sub(r"(?:[，,]\s*){2,}", "，", out)
    out = re.sub(r"^[，,：:]\s*", "", out)
    for rep in {replacement, "mate", "伙计"}:
        out = re.sub(rf"(?<![A-Za-z]){re.escape(rep)}([，,]\s*){re.escape(rep)}(?![A-Za-z])", rf"{rep}\1", out, flags=re.I)
    return out


def mentions_original_driver_name(text: str, style_id: Any) -> bool:
    p = _pattern(style_family(style_id))
    return bool(p and p.search(str(text or "")))
