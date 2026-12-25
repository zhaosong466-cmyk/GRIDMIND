"""Data model for a selectable GRIDMIND dialogue style."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DialogueStyle:
    id: str
    name: str
    short_label: str
    english: str
    tagline: str
    description: str
    tags: tuple[str, ...] = ()
    kind: str = "tts_prompt"  # tts_prompt | english_original | gp_audio_replay
    prompt_overlay: str = ""
    preview_lines: tuple[str, ...] = ()
    sample_dialogues: tuple[dict[str, str], ...] = ()
    exemplars: tuple[dict[str, Any], ...] = ()
    stats: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    tts_preview_text: str = ""
    # Optional, openly announced role-play warning shown on /styles (e.g. Ferrari).
    circus_notice: str = ""
    # Original-voice replay packs only: gp | marcus | bono | adami | bozzi | santi.
    voice_pack_id: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        """Serializable, secret-free representation for the /styles page."""
        return {
            "id": self.id,
            "name": self.name,
            "short_label": self.short_label,
            "english": self.english,
            "tagline": self.tagline,
            "description": self.description,
            "tags": list(self.tags),
            "kind": self.kind,
            "preview_lines": list(self.preview_lines),
            "sample_dialogues": [dict(d) for d in self.sample_dialogues],
            "tts_preview_text": self.tts_preview_text or (self.preview_lines[0] if self.preview_lines else ""),
            "stats": dict(self.stats),
            "provenance": dict(self.provenance),
            "circus_notice": self.circus_notice,
            "voice_pack_id": self.voice_pack_id,
            "exemplar_count": len(self.exemplars),
        }
