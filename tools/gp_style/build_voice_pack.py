"""Build the bundled fixed GP original-voice clip pack for gp_audio_replay mode.

Slices clean, universal GP phrases from locally downloaded public radio MP3s.
Uses VAD turn boundaries by default (accurate speech onsets/offsets) and relaxed
word-timestamp anchors only to omit rival names, lap counts or misleading lead-ins.

Output (bundled app asset, committed): pitwall/assets/gp_voice/*.mp3 + catalog.json
Usage:
    .venv/Scripts/python.exe -u tools/gp_style/build_voice_pack.py
"""
from __future__ import annotations

import io
import json
import pathlib
import re
import sys

import av
import numpy as np
from faster_whisper import WhisperModel

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_dataset import INITIAL_PROMPT, decode_16k  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "gp_corpus"
DEST_DIR = ROOT / "pitwall" / "assets" / "gp_voice"
DEST_DIR.mkdir(parents=True, exist_ok=True)


def norm_word(w: str) -> str:
    return re.sub(r"[^a-z0-9']", "", w.lower())


def find_in_window(words: list[dict], seq: list[str], lo_t: float, hi_t: float, after_idx: int = 0, last: bool = False) -> int | None:
    n = len(seq)
    # Overlap-based candidate index bounds tolerate Whisper word-boundary drift.
    idxs = [
        i for i in range(max(0, after_idx), len(words) - n + 1)
        if words[i + n - 1]["t1"] >= lo_t - 1.5 and words[i]["t0"] <= hi_t + 1.5
        and all(words[i + k]["t0"] >= lo_t - 2.5 and words[i + k]["t1"] <= hi_t + 2.5 for k in range(n))
    ]
    matches: list[int] = []
    for i in idxs:
        if [norm_word(words[i + k]["w"]) for k in range(n)] == seq:
            matches.append(i)
    if not matches:
        return None
    return matches[-1] if last else matches[0]


def encode_mp3(pcm_f32_16k: np.ndarray, out_path: pathlib.Path, rate: int = 44100) -> None:
    n_dst = max(1, int(round(len(pcm_f32_16k) * rate / 16000.0)))
    x = np.linspace(0, len(pcm_f32_16k) - 1, n_dst)
    y = np.interp(x, np.arange(len(pcm_f32_16k)), pcm_f32_16k).astype(np.float32)
    pcm_s16 = np.clip(y * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    c = av.open(buf, mode="w", format="mp3")
    st = c.add_stream("libmp3lame", rate=rate)
    st.cctx.layout = "mono"
    st.cctx.bit_rate = 64000
    frame = av.AudioFrame.from_ndarray(pcm_s16.reshape(1, -1), format="s16", layout="mono")
    frame.sample_rate = rate
    for pkt in st.encode(frame):
        c.mux(pkt)
    for pkt in st.encode(None):
        c.mux(pkt)
    c.close()
    out_path.write_bytes(buf.getvalue())


# spec tuple:
# (id, turn_match_substring, start_words|None, end_words|None, tags, keywords, scenes, zh_summary, prefer_longer_bool)
# When start_words/end_words are None, slice uses the full VAD turn [t0, t1] and its verified turn text.
SPECS = [
    ("ack_copy_max", "Copy, Max.", None, None, ("ack",), ["收到", "确认", "明白", "听到了"], ("race", "qualifying"), "收到（Copy，Max）", False),
    ("ack_copy_understood", "Yeah, copy that", None, None, ("ack",), ["收到", "确认", "明白"], ("race", "qualifying"), "收到，明白（Copy that, understood）", False),
    ("ack_understood_short", "Okay. Understood.", ["okay"], ["understood"], ("ack",), ["收到", "明白", "简单确认"], ("race", "qualifying"), "极短确认：OK，明白", False),
    ("ack_roger", "Roger. Understood.", None, None, ("ack",), ["收到", "明白", "确认"], ("race", "qualifying"), "收到，明白（Roger, understood）", False),
    ("box_understood", "Understood. Box.", None, None, ("pit_box",), ["进站", "box", "换胎", "pit", "进来"], ("race", "qualifying"), "进站指令：明白，Box（进站）", False),
    ("box_nice_job", "Nice job, Box", None, None, ("pit_box",), ["进站", "换胎", "box", "维修区", "快作业"], ("race", "qualifying"), "进站快作业：Nice job，Box，抓紧完成", False),
    ("box_red_flag", "Red flag box.", None, None, ("pit_box", "red_flag"), ["红旗", "red flag", "进站", "box"], ("race", "qualifying"), "红旗进站指令：Red flag，box", False),
    ("push_free_now", "OK, so free to push now", None, None, ("push",), ["push", "全力推", "推进", "放开", "加速"], ("race", "qualifying"), "放开推进：现在可以放开了 push", False),
    ("push_lets_go", "OK, push on max", None, None, ("push",), ["push", "推进", "走起来", "往前赶"], ("race", "qualifying"), "推进口令：继续 push，Let's go", False),
    ("push_happy_here", "happy for you to push from here", None, None, ("push",), ["可以推", "放开", "push", "从这里推"], ("race",), "明确确认：从这里开始放心 push", False),
    ("hold_inside", "Stay on the inside", None, None, ("defend",), ["防守", "内线", "守位置", "守住", "后车"], ("race",), "防守指令：守住内线，把它拿下", False),
    ("hold_position", "Hold position, Max", None, None, ("hold_position",), ["稳住", "保持位置", "别超", "位置", "防守"], ("race", "qualifying"), "稳住位置：Hold position，保持现状就好", False),
    ("tyre_plan_mgmt", "Keep on top management", None, None, ("tyre",), ["轮胎管理", "保胎", "计划", "管着", "磨损"], ("race",), "轮胎/节奏管理：按计划管着点", False),
    ("tyre_longer_keep_top", "We may wish to be going longer", None, None, ("tyre", "stint"), ["跑长", "stint", "延长", "窗口", "多跑", "轮胎"], ("race",), "拉长 stint 倾向：现在不错，可能多跑一段，先管着", False),
    ("energy_gap_mgmt", "Great job with the gaps and the battery", ["great", "job"], ["battery"], ("energy", "电量管理"), ["电量", "电池", "ers", "回收", "放电", "差距管理"], ("race",), "电量与差距管理被表扬：gaps 和电量管得很好", False),
    ("pace_better_late", "Better late than never", ["good", "pace"], ["never"], ("pace",), ["pace", "节奏", "不错", "幽默", "追赶"], ("race",), "肯定带一点冷幽默：现在 pace 不错，晚到总比不到好", False),
    ("stint_finish_it", "Just finish it off", None, None, ("stint",), ["stint", "跑完", "坚持", "这段", "收尾"], ("race",), "跑完这段 stint：把这一段收好尾", False),
    ("vsc_ending_dash", "VSC, VSC ending", None, None, ("vsc",), ["vsc", "虚拟安全车", "结束", "恢复", "绿旗", "仪表"], ("race",), "VSC 即将结束：看仪表，准备恢复比赛", False),
    ("sc_window_go", "safety car window over them", ["however"], ["go"], ("safety_car",), ["安全车", "sc", "窗口", "机会", "进站机会"], ("race",), "安全车窗口机会：对他们有安全车窗口，机会来了", False),
    ("weather_changing", "conditions are changing a little bit", ["yeah"], ["here"], ("weather",), ["天气", "条件", "变化", "风", "赛道"], ("race", "qualifying"), "赛道条件变化提醒：场上条件正在起变化", False),
    ("gamesmanship_ignore", "don't fall for the gamesmanship", ["just", "don't"], ["gamesmanship"], ("calm",), ["挑衅", "心理战", "别理他", "别上当", "骂对手"], ("race",), "情绪稳住：别上他的心理战的当", False),
    ("tough_work_ahead", "We have some work to do", ["we", "have"], ["do"], ("calm",), ["难", "困难", "落后", "难开", "怎么办"], ("race", "qualifying"), "直面困难：还有活要干，得加把劲", False),
    ("praise_mega_lap", "Mega, mega lap.", None, None, ("praise",), ["好圈", "漂亮", "排位", "飞驰圈", "快圈"], ("qualifying",), "夸赞好圈：Mega, mega lap", False),
    ("praise_pole", "That's pole position, mate", ["pole"], ["position"], ("praise",), ["杆位", "pole", "第一", "p1"], ("qualifying",), "杆位/头名达成：Pole position", False),
    ("praise_pure_class", "Pure class, mate", ["pure"], ["class"], ("praise",), ["漂亮", "完美", "大师级", "高光"], ("race", "qualifying"), "高度赞赏：Pure class（大师级发挥）", True),
    ("praise_what_a_lap", "What a lap. What a lap.", ["what", "a", "lap", "what"], ["lap"], ("praise",), ["好圈", "漂亮", "单圈"], ("race", "qualifying"), "惊叹单圈表现：What a lap！这圈真棒", False),
    ("praise_brilliant_drive", "Brilliant. Brilliant drive", ["brilliant", "brilliant"], ["mate"], ("praise",), ["赢", "胜利", "冠军", "夺冠", "完美周末"], ("race",), "赛后盛赞：Brilliant drive，brilliant weekend，干得漂亮 mate", False),
    ("praise_untouchable", "You were untouchable", ["well", "done"], ["untouchable"], ("praise",), ["无敌", "统治", "赢了", "碰不到"], ("qualifying", "race"), "统治级赞赏：你简直无人能碰（untouchable）", True),
    ("comfort_head_high", "You can be proud of that, mate", ["you", "have"], ["high"], ("comfort",), ["骄傲", "遗憾", "没赢", "尽力了", "安慰"], ("race",), "失利时的硬气安慰：该为自己骄傲，把头抬起来", False),
    ("fight_to_end", "we will fight to the end", ["we", "will"], ["mate"], ("motivate",), ["不放弃", "拼到底", "最后", "战斗"], ("race",), "战斗到底：我们会拼到最后，mate", False),
]


def main() -> None:
    turns = json.loads((CACHE / "turns_clustered.json").read_text(encoding="utf-8"))
    # Prefer turns that passed refinement clean GP filter (high speaker purity) where available
    refined_p = CACHE / "refined" / "gp_clean_turns.json"
    clean_ids = set()
    if refined_p.exists():
        clean_ids = {t["turn_id"] for t in json.loads(refined_p.read_text(encoding="utf-8"))}

    model = WhisperModel(str(ROOT / "models" / "whisper"), device="cpu", compute_type="int8", cpu_threads=8)
    cache_by_clip: dict[str, tuple[np.ndarray, list[dict]]] = {}
    catalog: list[dict] = []

    for cid, match_sub, sw, ew, tags, kws, scenes, zh, prefer_longest in SPECS:
        cand = [t for t in turns if match_sub.lower() in (t.get("text") or "").lower() and float(t.get("avg_logprob", -9)) >= -0.8]
        if not cand:
            print(f"[skip] {cid}: no candidate turn matching {match_sub!r}", flush=True)
            continue
        # Prefer clean-verified GP turns, then higher ASR confidence
        cand.sort(key=lambda t: (1 if t["turn_id"] in clean_ids else 0, float(t.get("avg_logprob", -9))), reverse=True)
        placed = False
        for t in cand:
            rel = t["clip_path"]
            mp3_path = ROOT / rel
            if not mp3_path.exists():
                continue
            if sw is None and ew is None:
                st_s = max(0.0, float(t["t0"]))
                en_s = min(t["t1"] * 1.0, float(t["t1"]))
                text_en = str(t["text"]).strip()
            else:
                if rel not in cache_by_clip:
                    yy = decode_16k(mp3_path)
                    segs, _info = model.transcribe(
                        yy, language="en", beam_size=5, word_timestamps=True,
                        initial_prompt=INITIAL_PROMPT, condition_on_previous_text=False,
                    )
                    ws = [{"w": w.word, "t0": float(w.start), "t1": float(w.end)} for s in segs for w in (s.words or [])]
                    cache_by_clip[rel] = (yy, ws)
                ws = cache_by_clip[rel][1]
                t0, t1 = float(t["t0"]), float(t["t1"])
                i = 0 if sw is None else find_in_window(ws, [norm_word(x) for x in sw], t0, t1)
                if i is None:
                    continue
                j_start = i if len(sw or ()) <= 1 else i + len(sw) - 1
                j = None if ew is None else find_in_window(ws, [norm_word(x) for x in ew], t0, t1, after_idx=j_start, last=prefer_longest)
                if j is None and ew is not None:
                    # Fallback: any matching end after start within window
                    j = find_in_window(ws, [norm_word(x) for x in ew], t0, t1, after_idx=j_start, last=True)
                if j is None:
                    continue
                j_end = j + len(ew) - 1
                st_s = max(0.0, float(ws[i]["t0"]) - 0.08)
                en_s = min(len(cache_by_clip[rel][0]) / 16000.0, float(ws[j_end]["t1"]) + 0.14)
                text_en = re.sub(r"\s+([.,?!])", r"\1", " ".join(w["w"].strip() for w in ws[i:j_end + 1])).strip()
            dur = en_s - st_s
            if dur < 0.4 or dur > 14.0:
                continue
            if text_en.strip():
                base_t = text_en.strip(" ,.")
                text_en = base_t + "."
            else:
                text_en = ""
            if rel not in cache_by_clip:
                cache_by_clip[rel] = (decode_16k(mp3_path), [])
            y = cache_by_clip[rel][0]
            a, b = int(st_s * 16000), int(en_s * 16000)
            out_mp3 = DEST_DIR / f"{cid}.mp3"
            encode_mp3(y[a:b], out_mp3)
            entry = {
                "id": cid,
                "file": f"{cid}.mp3",
                "duration_s": round(dur, 2),
                "text_en": text_en,
                "zh_summary": zh,
                "tags": list(tags),
                "keywords": kws,
                "scenes": list(scenes),
            }
            catalog.append(entry)
            print(f"[ok] {cid:<24} {dur:>5.2f}s {out_mp3.stat().st_size//1024:>3d}KB | {text_en}", flush=True)
            placed = True
            break
        if not placed:
            print(f"[skip] {cid}: candidates could not be sliced cleanly", flush=True)

    # Remove stale mp3 files in DEST_DIR that are no longer in catalog (only files we own)
    keep = {e["file"] for e in catalog}
    for mp3 in DEST_DIR.glob("*.mp3"):
        if mp3.name not in keep:
            mp3.unlink()

    total_bytes = sum((DEST_DIR / e["file"]).stat().st_size for e in catalog)
    meta = {
        "name": "GRIDMIND GP Fixed Voice Pack (2025 Public Team Radio excerpts)",
        "description": "Short, locally-cut universal GP radio segments for AI-guided fixed voice playback. Copyrights belong to original rights holders; included as short non-official fan-research excerpts only.",
        "clip_count": len(catalog),
        "total_bytes": total_bytes,
        "clips": catalog,
    }
    (DEST_DIR / "catalog.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[done] {len(catalog)} clips, total MP3 size = {total_bytes/1024:.1f} KB", flush=True)


if __name__ == "__main__":
    main()
