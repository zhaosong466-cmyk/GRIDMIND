from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from pitwall import gp_voice, radio_voice
from pitwall.ai.rules import sanitize_response
from pitwall.config import Config
from pitwall.driver_names import (
    is_name_restricted_style,
    mentions_original_driver_name,
    redact_original_driver_names,
    style_family,
)
from pitwall.ferrari_circus import FERRARI_CIRCUS_IDS, PIT_TRAP_FALLBACKS, FerrariCircus, is_ferrari_circus_style, obeys_wrong_pit_cue
from pitwall.service import EngineerService
from pitwall.styles import STYLE_REGISTRY, build_style_block, get_style, mock_style_reply
from pitwall.telemetry.state import RaceState

CJK = re.compile(r"[\u4e00-\u9fff]")
SCENES = {"qualifying", "sc_vsc", "mistake_contact", "pit_strategy", "tyre_management", "wet_weather", "penalty", "triumph", "race_pace"}
ENGLISH_TTS = ("marcus_mercedes_en", "bono_mercedes_en", "adami_ferrari_en", "bozzi_ferrari_en", "santi_ferrari_en")
REPLAY_EXPECTED = {
    "gp_audio_replay": ("gp", 21),
    "marcus_audio_replay": ("marcus", 18),
    "bono_audio_replay": ("bono", 16),
    "adami_audio_replay": ("adami", 11),
    "bozzi_audio_replay": ("bozzi", 12),
    "santi_audio_replay": ("santi", 13),
}
ALL_REAL_NAMES = re.compile(
    r"(?<![A-Za-z])(?:Max|Verstappen|George|Russell|Kimi|Antonelli|Andrea|Lewis|Hamilton|Charles|Leclerc|Norris|Piastri|Sainz|Albon)(?![A-Za-z])",
    re.I,
)


def test_registry_has_twenty_four_modes_for_engineers_and_original_english() -> None:
    # 1 default + original_english + 5 engineers x 3 editions + Santi (3) + 2 McLaren 2026 engineers x 2 TTS editions = 24
    assert len(STYLE_REGISTRY) == 24
    assert "bono_mercedes" in STYLE_REGISTRY and get_style("bono_mercedes").short_label == "Bono 风格"
    assert "marcus_mercedes" in STYLE_REGISTRY and "Bono" not in get_style("marcus_mercedes").name
    assert "bono_mercedes" not in STYLE_REGISTRY or "Dudley" not in get_style("bono_mercedes").prompt_overlay
    for sid in ENGLISH_TTS:
        st = get_style(sid)
        assert st.kind == "english_original" and st.id == sid
    for sid, (slug, _n) in REPLAY_EXPECTED.items():
        st = get_style(sid)
        assert st.kind == "gp_audio_replay" and st.voice_pack_id == slug
        assert build_style_block(sid, user_text="进站") == ""
    for sid in ("adami_ferrari_en", "bozzi_ferrari_en"):
        assert sid in FERRARI_CIRCUS_IDS and is_ferrari_circus_style(sid) and "马戏团表演" in get_style(sid).circus_notice
        line = PIT_TRAP_FALLBACKS[sid]
        safe, issues = sanitize_response(line)
        assert not issues and safe == line and obeys_wrong_pit_cue(line)
    assert all(sid not in FERRARI_CIRCUS_IDS for sid in ("marcus_mercedes", "marcus_mercedes_en", "bono_mercedes", "bono_mercedes_en", "marcus_audio_replay", "bono_audio_replay", "adami_audio_replay", "bozzi_audio_replay", "santi_ferrari", "santi_ferrari_en", "santi_audio_replay"))


def test_real_bono_is_the_2025_mercedes_12_style_not_the_russell_dudley_corpus() -> None:
    bono = get_style("bono_mercedes")
    marcus = get_style("marcus_mercedes")
    assert "彼得·博宁顿" in bono.name and "马库斯" not in bono.name
    # New Bono corpus: 46 clips / 90 ASR candidates / 37 clean -> not the old 106-clip text.
    assert "46 条" in bono.stats["原始音频规模"] and "90 个候选轮次" in bono.stats["切分与识别"]
    assert "37 个 Bono" in bono.stats["用于蒸馏的 Bono 净语音"] and "25 轮" in bono.stats["用于蒸馏的 Bono 净语音"]
    assert "2.96" in bono.stats["语速特征（实测）"] and "6 个英文词" in bono.stats["句长分布（实测）"]
    assert "0.34" in bono.stats["接话延迟（实测）"] and "132 Hz" in bono.stats["音高特征（实测）"]
    assert "最快的那个人" in "\n".join(bono.preview_lines) or "好样的" in "\n".join(bono.preview_lines)
    assert "Dudley" in marcus.name or "马库斯" in marcus.name
    assert "106 条" in marcus.stats["原始音频规模"] and "203 个候选轮次" in marcus.stats["切分与识别"]
    assert "61 个 Marcus" in marcus.stats["用于蒸馏的 Marcus 净语音"]
    assert "bono_mercedes" in STYLE_REGISTRY and "marcus_mercedes" in STYLE_REGISTRY
    assert "Bono" not in marcus.prompt_overlay and "Dudley" in marcus.description


@pytest.mark.parametrize("sid", list(ENGLISH_TTS))
def test_english_tts_styles_are_pure_english_guarded_and_cover_nine_scenes(sid: str) -> None:
    st = get_style(sid)
    assert 18 <= len(st.exemplars) <= 35
    assert {e["scene"] for e in st.exemplars} == SCENES
    assert 2 <= len(st.preview_lines) <= 4 and st.tts_preview_text
    texts = [*st.preview_lines, st.tts_preview_text, *(d["engineer"] for d in st.sample_dialogues), *(d["driver"] for d in st.sample_dialogues)]
    for e in st.exemplars:
        texts.extend([str(e.get("engineer", "")), str(e.get("driver", ""))])
    for text in texts:
        assert not CJK.search(text), (sid, text)
    for text in [*st.preview_lines, st.tts_preview_text, *(d["engineer"] for d in st.sample_dialogues), *(e["engineer"] for e in st.exemplars)]:
        safe, issues = sanitize_response(text)
        assert not issues and safe == text, (sid, text, issues)
        # No real driver names in engineer speech.
        assert not ALL_REAL_NAMES.search(text), (sid, text)
    block = build_style_block(sid, user_text="Should we box now for the undercut?", gear="standard")
    assert st.prompt_overlay.strip() in block and "Driver:" in block and "You:" in block
    for msg in (
        "Do we box now? Should we pit?", "These tyres have no grip at all.", "Safety car is out, what now?",
        "I made a mistake, sorry.", "We won! P1!", "Hello there.",
    ):
        m = mock_style_reply(sid, kind="reply", user_text=msg, snap={"live": True})
        assert m and m.startswith("Demo (") and not CJK.search(m), (sid, m)
        safe, issues = sanitize_response(m)
        assert not issues and safe == m and not ALL_REAL_NAMES.search(m)


def test_no_real_driver_names_in_any_restricted_style_runtime_text() -> None:
    checked = 0
    for sid, st in STYLE_REGISTRY.items():
        if not style_family(sid):
            continue
        assert is_name_restricted_style(sid)
        texts: list[tuple[str, str]] = [("prompt", st.prompt_overlay), ("tts", st.tts_preview_text)]
        for i, p in enumerate(st.preview_lines):
            texts.append((f"preview{i}", p))
        for i, d in enumerate(st.sample_dialogues):
            for k in ("context", "driver", "engineer", "source_en"):
                if d.get(k):
                    texts.append((f"sample{i}.{k}", str(d[k])))
        for i, e in enumerate(st.exemplars):
            for k in ("keywords", "context", "driver", "engineer", "source_en"):
                v = e.get(k)
                if isinstance(v, list):
                    v = " ".join(map(str, v))
                if v:
                    texts.append((f"ex{i}.{k}", str(v)))
        for name, text in texts:
            checked += 1
            assert not mentions_original_driver_name(text, sid), (sid, name, text[:120])
            assert not ALL_REAL_NAMES.search(text), (sid, name, text[:120])
    assert checked > 1200


def test_driver_name_redaction_is_deterministic_for_all_restricted_families() -> None:
    assert redact_original_driver_names("Max, box box. Max is pushing.", "gp_lambiase_en") == "mate, box box. mate is pushing."
    # Lower-case 'max' as in 'max speed' is not a driver name.
    assert redact_original_driver_names("Check your max speed on the straight.", "gp_lambiase_en") == "Check your max speed on the straight."
    assert redact_original_driver_names("维斯塔潘，稳住。", "gp_lambiase") == "伙计，稳住。"
    cases = {
        "marcus_mercedes": ("George, stay calm. Russell is quick, George.", ["George", "Russell"]),
        "bono_mercedes": ("Kimi, okay mate, you're okay. Antonelli, good job.", ["Kimi", "Antonelli"]),
        "adami_ferrari": ("Lewis,我在看。Hamilton 的赛车，伙计。", ["Lewis", "Hamilton"]),
        "bozzi_ferrari": ("Charles，box this lap。Leclerc 明白。", ["Charles", "Leclerc"]),
    }
    for sid, (raw, names) in cases.items():
        out = redact_original_driver_names(raw, sid)
        for n in names:
            assert n not in out, (sid, out)
        assert ("伙计" in out) or ("mate" in out)
    assert redact_original_driver_names("Stay out, Lewis.", "adami_ferrari_en") == "Stay out, mate."
    assert redact_original_driver_names("Charles, full push.", "bozzi_ferrari_en") == "mate, full push."
    # Unrelated styles keep their text unchanged.
    assert redact_original_driver_names("Max is fast.", "default") == "Max is fast."
    assert redact_original_driver_names("Lewis said so.", "original_english") == "Lewis said so."
    # Live mock boundary is redacted for Chinese and English styles.
    for sid in ("marcus_mercedes", "bono_mercedes", "adami_ferrari", "bozzi_ferrari", "gp_lambiase", "gp_lambiase_en"):
        for q in ("现在进站吗？", "这套胎没抓地。", "我们赢了！", "我失误了。", "刚才怎么回事？"):
            m = mock_style_reply(sid, user_text=q, snap={"live": True})
            if m:
                assert not mentions_original_driver_name(m, sid), (sid, m)
                assert not ALL_REAL_NAMES.search(m), (sid, m)


def test_original_voice_catalogs_exclude_names_are_small_and_build_wav() -> None:
    total_new_bytes = 0
    for style_id, (slug, expected_count) in REPLAY_EXPECTED.items():
        voice = gp_voice if slug == "gp" else radio_voice.PackAdapter(slug)
        pack = voice.load_pack()
        assert pack["total_count"] == expected_count, slug
        clips = pack["clips"]
        assert len(clips) >= 11
        ids = [c["id"] for c in clips]
        assert len(set(ids)) == len(ids)
        for c in clips:
            assert c.get("text_en") and c.get("zh_summary") and c.get("keywords") and c.get("scenes")
            assert not ALL_REAL_NAMES.search(c["text_en"]), (slug, c["id"], c["text_en"])
            assert not mentions_original_driver_name(c["text_en"], style_id)
            assert not ALL_REAL_NAMES.search(c["zh_summary"]), (slug, c["id"])
            p = voice.clip_mp3_path(c["id"])
            assert p is not None and p.exists() and p.stat().st_size > 3000
            total_new_bytes += p.stat().st_size if slug != "gp" else 0
        wav, dur, valid = voice.build_combined_wav(ids[:2], max_clips=2)
        assert valid == ids[:2] and wav[:4] == b"RIFF" and dur > 1.0
        assert voice.clip_mp3_path("../../config") is None
        assert voice.clip_mp3_path("nope") is None
        query = "我们拿到杆位了，好样的" if slug in {"gp", "marcus", "bono"} else "这圈很干净，做得不错"
        chosen = voice.local_select(query, None, {"session": {"type": "排位赛"}}, max_clips=2)
        assert chosen and all(cid in ids for cid in chosen) and len(chosen) <= 2
    # Five added packs together stay comfortably lightweight (~1.26 MB), bundled as short fan-research excerpts.
    assert 700_000 < total_new_bytes < 1_500_000
    gp_cat = (gp_voice.VOICE_DIR / "catalog.json").read_text(encoding="utf-8")
    assert "ack_copy_max" not in gp_cat and "praise_untouchable" not in gp_cat


class _Audio:
    def __init__(self) -> None:
        self.clip_plays: list[bytes] = []
        self.tts_spoken: list[str] = []

    def play_clip_wav(self, wav_bytes: bytes, token=None) -> dict:
        self.clip_plays.append(wav_bytes)
        return {"ok": True, "message": "playing clips"}

    def enqueue_speech(self, text: str, generation) -> None:
        self.tts_spoken.append(text)

    def cancel_speech(self) -> None:
        pass

    def set_speech_token(self, token: int) -> None:
        pass

    def status(self) -> dict:
        return {"speaking": False, "listening": False}


def test_each_new_original_voice_style_selects_and_plays_only_its_own_real_clips(tmp_path: Path) -> None:
    async def run() -> None:
        for idx, (style_id, (slug, expected_count)) in enumerate(REPLAY_EXPECTED.items()):
            if slug == "gp":
                continue
            cfg = Config(tmp_path / f"cfg_{idx}.json")
            cfg.update({"dialogue_style": style_id})
            audio = _Audio()
            svc = EngineerService(cfg, RaceState(), audio=audio, mock=True)
            await svc.submit_text("现在进站吗？我们能继续推进吗？")
            if svc._current_task is not None:  # noqa: SLF001
                await asyncio.wait_for(svc._current_task, timeout=3)  # noqa: SLF001
            await asyncio.sleep(0.02)
            assert audio.tts_spoken == []  # screen explanation never overlaps real voice
            assert len(audio.clip_plays) == 1 and audio.clip_plays[0][:4] == b"RIFF"
            reply = svc.messages[-1]
            meta = reply["meta"]
            assert meta["dialogue_style"] == style_id and meta["clip_played"] is True
            ids = meta["gp_clip_ids"]
            assert ids and len(ids) <= 3
            pack = radio_voice.load_pack(slug)
            assert all(cid in pack["by_id"] for cid in ids)
            assert meta["clip_engineer_label"] == pack["engineer_label"]
            assert pack["engineer_label"] in reply["text"] and "真实原声" in reply["text"]
            for b in meta["gp_clips"]:
                assert not ALL_REAL_NAMES.search(b["text_en"]) and not ALL_REAL_NAMES.search(reply["text"])
            again = await svc.replay_gp_clips(ids, style_id=style_id)
            assert again["ok"] and len(audio.clip_plays) == 2
            assert pack["engineer_label"] in again["message"]
            trial = await svc.preview_style_trial(style_id, "现在轮胎没抓地了，怎么办？")
            assert trial["ok"] and trial["simulated"] is True and trial["clips"]
            for c in trial["clips"]:
                assert c["id"] in pack["by_id"] and f"style_id={style_id}" in c["audio_url"]
                assert not ALL_REAL_NAMES.search(c["text_en"])
    asyncio.run(run())


def test_english_tts_mock_and_style_resolution_remain_distinct_from_real_voice(tmp_path: Path) -> None:
    assert len({get_style(s).name for s in ("marcus_mercedes", "marcus_mercedes_en", "marcus_audio_replay")}) == 3
    assert len({get_style(s).short_label for s in ("bono_mercedes", "bono_mercedes_en", "bono_audio_replay")}) == 3
    d = FerrariCircus()
    for sid in ("adami_ferrari_en", "bozzi_ferrari_en"):
        p = d.begin_turn(style_id=sid, kind="reply", source="text", ack=False, user_text="继续跑")
        assert p.ferrari is True
    # Viewing/trial preview never triggers live performance state.
    assert d.pending_replay_text is None and d.pending_misanswer is None and d.pending_pit_error is None
