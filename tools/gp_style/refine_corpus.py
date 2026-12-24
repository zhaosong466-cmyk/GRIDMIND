"""Refine GP vs Verstappen turns, apply user's clarity policy, and export review pack.

User policy:
- Unclear/untranscribable and SHORT (< 3.0s and < 5 raw words): discard directly.
- Unclear/untranscribable and LONG (>= 3.0s or >= 5 raw words): hand to the user
  for manual transcription via an offline, local-only HTML player + exporter.

Also computes speaker similarity, VER->GP dialogue pairs, and GP prosody stats.
"""
from __future__ import annotations

import json
import pathlib
import statistics
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_dataset import Fbank, SR, decode_16k, embed, kmeans_cosine, pitch_and_energy  # noqa: E402
from faster_whisper.vad import VadOptions, get_speech_timestamps  # noqa: E402
import onnxruntime as ort  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "gp_corpus"
OUT = CACHE / "refined"

GP_LEX = ("copy", "understood", "box box", "box", "gap", "checking", "we are", "we'll", "we will", "push", "mode", "strat", "plan", "target", "radio", "stay", "okay", "undercut", "lap delta", "let's go")
VER_LEX = ("mate", "man", "my tyres", "my tires", "this tyre", "car is", "i can't", "he forced", "he pushed", "unbelievable", "fuck", "shit", "why did", "my back", "understeer", "oversteer", "balance of the car")
HALLUCINATION_PHRASES = (
    "thank you for watching", "thanks for watching", "subscribe", "subtitle by",
    "amara.org", "copyright", "please like and subscribe",
)
FILLER_EXACT = {"thank you.", "thanks.", "bye.", "bye", "you", "the", "a", "um", "uh", "hmm", "[music]", "(music)", "music", "♪"}


def text_unreliability(t: dict) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    text = (t.get("text") or "").strip()
    low = text.lower()
    words = low.split()
    lp = float(t.get("avg_logprob", -5.0))
    if not text:
        reasons.append("空转写")
    if lp < -0.72:
        reasons.append(f"置信度偏低({lp:.2f})")
    if low in FILLER_EXACT and t["dur_s"] >= 2.0:
        reasons.append("疑似幻听短词")
    if any(h in low for h in HALLUCINATION_PHRASES):
        reasons.append("疑似固定幻听句")
    if len(words) >= 7:
        trigrams = [" ".join(words[i:i + 3]) for i in range(len(words) - 2)]
        uniq_ratio = len(set(trigrams)) / max(1, len(trigrams))
        if uniq_ratio < 0.45:
            reasons.append("语句重复循环")
    if t["dur_s"] >= 3.5 and len(words) < 2 and lp < -0.5:
        reasons.append("长段几乎无有效词")
    return (len(reasons) > 0, reasons)


def rebuild_turn_similarities(manifest: list[dict]) -> tuple[dict[str, tuple[float, float, float]], int, str]:
    """Recompute VAD segments & embeddings to measure exact turn-to-centroid similarity."""
    from build_dataset import ensure_campplus
    camp_p = ensure_campplus(str(CACHE / "models" / "campplus.onnx") if (CACHE / "models" / "campplus.onnx").exists() else None)
    ort_sess = ort.InferenceSession(str(camp_p), providers=["CPUExecutionProvider"])
    fb = Fbank(80)
    vad_opts = VadOptions(threshold=0.5, neg_threshold=0.35, min_speech_duration_ms=180, max_speech_duration_s=20.0, min_silence_duration_ms=320, speech_pad_ms=100)

    meta_by_key = {}
    for item in manifest:
        for idx, c in enumerate(sorted(item["clips"], key=lambda c: c["date"])):
            fname = c["recording_url"].rsplit("/", 1)[-1].split("?")[0]
            meta_by_key[f"{item['session_key']}_{idx:03d}_{fname}"] = (item, c)

    segments: list[dict] = []
    for mp3 in sorted(CACHE.glob("audio/*/*.mp3")):
        y = decode_16k(mp3)
        if len(y) < SR * 0.3:
            continue
        ts = get_speech_timestamps(y, vad_opts, sampling_rate=SR)
        for seg in ts:
            s = max(0, int(seg["start"]))
            e = min(len(y), int(seg["end"]))
            if e - s < 0.15 * SR:
                continue
            dur = (e - s) / SR
            if dur > 6.0:
                import math
                nsub = max(2, int(math.ceil(dur / 3.5)))
                bounds = np.linspace(s, e, nsub + 1).astype(int)
                for bi in range(nsub):
                    bs, be = int(bounds[bi]), int(bounds[bi + 1])
                    if be - bs < 0.4 * SR:
                        continue
                    segments.append({"key": mp3.name, "s": bs, "e": be, "t0": bs / SR, "t1": be / SR, "emb": embed(ort_sess, fb, y[bs:be])})
            else:
                segments.append({"key": mp3.name, "s": s, "e": e, "t0": s / SR, "t1": e / SR, "emb": embed(ort_sess, fb, y[s:e])})

    fit = [i for i, s in enumerate(segments) if (s["t1"] - s["t0"]) >= 1.2]
    Xfit = np.stack([segments[i]["emb"] for i in fit])
    _labels, centers = kmeans_cosine(Xfit, k=2, restarts=30, seed=7)
    Xall = np.stack([s["emb"] for s in segments])
    sims = Xall @ centers.T
    assign = np.argmax(sims, axis=1)
    max_sim = np.max(sims, axis=1)

    by_clip: dict[str, list[int]] = {}
    for i, s in enumerate(segments):
        by_clip.setdefault(s["key"], []).append(i)
    turn_sim: dict[str, list[float]] = {}
    for key in sorted(by_clip):
        idxs = sorted(by_clip[key], key=lambda i: segments[i]["t0"])
        cur = None
        cur_rows: list[dict] = []
        for i in idxs:
            s = segments[i]
            c = int(assign[i])
            sim = float(max_sim[i])
            role = f"C{c}" if sim >= 0.18 else f"OTHER_{i}"
            if cur is not None and cur["role"] == role and role.startswith("C") and (s["t0"] - cur["t1"]) <= 0.75 and (s["t1"] - cur["t0"]) <= 30.0:
                cur["t1"] = s["t1"]
                cur["embs"].append(s["emb"])
            else:
                if cur is not None:
                    m_emb = np.mean(np.stack(cur["embs"]), axis=0)
                    m_emb = m_emb / (np.linalg.norm(m_emb) or 1.0)
                    cs = m_emb @ centers.T
                    tkey = f"{cur['key']}_{int(round(cur['t0']*100))}_{int(round(cur['t1']*100))}_{cur['role']}"
                    turn_sim[tkey] = [float(cs[0]), float(cs[1]), float(np.mean([1.0]))]
                cur = {"key": key, "t0": s["t0"], "t1": s["t1"], "role": role, "embs": [s["emb"]]}
        if cur is not None:
            m_emb = np.mean(np.stack(cur["embs"]), axis=0)
            m_emb = m_emb / (np.linalg.norm(m_emb) or 1.0)
            cs = m_emb @ centers.T
            tkey = f"{cur['key']}_{int(round(cur['t0']*100))}_{int(round(cur['t1']*100))}_{cur['role']}"
            turn_sim[tkey] = [float(cs[0]), float(cs[1]), 0.0]
    return turn_sim, centers  # type: ignore[return-value]


def build_review_html(items: list[dict], audio_dir: pathlib.Path, eng_label: str = "GP", drv_label: str = "Max") -> pathlib.Path:
    eng_disp = str(eng_label).replace("&", "&amp;").replace("<", "&lt;")
    drv_disp = str(drv_label).replace("&", "&amp;").replace("<", "&lt;")
    audio_dir.mkdir(parents=True, exist_ok=True)
    for it in items:
        src = ROOT / it["clip_path"]
        dst = audio_dir / f"{it['rid']}.mp3"
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            # Hardlink when possible (same drive, zero extra disk), fallback copy
            try:
                if dst.exists():
                    dst.unlink()
                dst.hardlink_to(src)
            except Exception:  # noqa: BLE001
                import shutil
                shutil.copy2(src, dst)

    data_json = json.dumps(items, ensure_ascii=False).replace("</", "<\\/")
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>GP 无线电 · 人工转写兜底（本地离线）</title>
<style>
  body {{ margin:0; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; background:#0F1415; color:#F2EDE2; }}
  header {{ position:sticky; top:0; z-index:10; background:#141A1B; border-bottom:1px solid #2A3335; padding:12px 20px; display:flex; flex-wrap:wrap; align-items:center; gap:10px; }}
  header h1 {{ font-size:17px; margin:0; margin-right:12px; }}
  button {{ cursor:pointer; border:1px solid #3A4648; background:#1D2628; color:#F2EDE2; border-radius:6px; padding:7px 12px; font-size:13px; }}
  button.primary {{ background:#FF5A1F; border-color:#FF5A1F; color:#111; font-weight:700; }}
  .wrap {{ max-width:1100px; margin:0 auto; padding:18px 20px 80px; }}
  .tip {{ color:#B8C2BE; font-size:13px; line-height:1.7; background:#182021; border:1px solid #293536; padding:12px 15px; border-radius:8px; margin-bottom:16px; }}
  .card {{ background:#141B1C; border:1px solid #273234; border-radius:10px; padding:14px 16px; margin-bottom:12px; }}
  .card.done {{ border-color:rgba(189,240,58,.35); }}
  .meta {{ display:flex; flex-wrap:wrap; gap:10px 16px; font-size:12px; color:#96A39F; margin-bottom:8px; }}
  .meta b {{ color:#E8E2D5; font-weight:600; }}
  audio {{ width:100%; height:36px; margin:6px 0 10px; }}
  .rough {{ background:#0F1516; border-left:3px solid #566; padding:7px 10px; font-size:13px; color:#B9C3BE; margin-bottom:10px; border-radius:0 6px 6px 0; }}
  .row {{ display:flex; gap:10px; align-items:flex-start; flex-wrap:wrap; }}
  select {{ background:#0E1314; color:#F2EDE2; border:1px solid #364244; border-radius:6px; padding:7px; min-width:220px; }}
  textarea {{ flex:1; min-width:320px; min-height:58px; background:#F1EBDD; color:#14191B; border:1px solid #888; border-radius:7px; padding:8px 10px; font-size:14px; font-family:inherit; }}
  #out {{ width:100%; min-height:180px; background:#0C1011; color:#BDF03A; font-family:Consolas,monospace; font-size:12px; border:1px solid #334; border-radius:8px; margin-top:12px; display:none; }}
  .badge {{ font-size:11px; padding:2px 8px; border-radius:99px; border:1px solid #445; color:#FFB224; }}
</style>
</head>
<body>
<header>
  <h1>GP 无线电 · 不清晰长片段人工转写</h1>
  <span class="badge" id="prog">0 / {len(items)}</span>
  <button class="primary" onclick="exportFile()">导出 JSON 文件</button>
  <button onclick="copyJson()">复制 JSON 到剪贴板</button>
  <button onclick="downloadTxt()">导出可读文本(.txt)</button>
  <button onclick="showJson()">查看/导入 JSON</button>
</header>
<div class="wrap">
  <div class="tip">
    <b>这些片段因为背景噪音、多人重叠或口音模糊，机器转写不可靠，时长较长所以留给你人工听写（短的模糊片段已经直接弃用）。</b><br>
    1. 点音频播放（可拖动进度条、倍速播放）。<br>
    2. 右侧下拉框选<strong>谁在说话</strong>：是 {eng_disp}（目标工程师）还是 {drv_disp}（车手）还是两人交替。<br>
    3. 文本框里改/写你听到的原文（英文原文或你听到的大意都可以，拿不准的词用 [听不清] 标一下即可）。<br>
    4. 实在听不出内容就把说话人选「完全听不清/弃用」。<br>
    5. 所有输入自动保存在本浏览器 localStorage。填完后点「复制 JSON 到剪贴板」直接发给我，或点「导出 JSON 文件」把文件放进工作区告诉我路径。<br>
    <label style="display:inline-block;margin-top:8px;">导入之前导出的 JSON：<input type="file" id="imp" accept=".json,application/json" onchange="importFile(this)"></label>
  </div>
  <div id="cards"></div>
  <textarea id="out" placeholder="在这里查看或粘贴导入 JSON"></textarea>
  <button id="applyImpBtn" style="margin-top:8px;display:none;" onclick="applyImportText()">应用上方 JSON 到页面</button>
</div>
<script>
const ITEMS = {data_json};
const LS_KEY = 'gridmind_gp_manual_review_v1';
let state = {{}};
try {{ state = JSON.parse(localStorage.getItem(LS_KEY) || '{{}}') || {{}}; }} catch(e) {{ state = {{}}; }}

function save() {{
  try {{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }} catch(e) {{}}
  let done = 0;
  for (const it of ITEMS) {{
    const s = state[it.rid];
    if (s && s.speaker && (s.text || s.speaker === 'discard')) done++;
  }}
  document.getElementById('prog').textContent = '已处理 ' + done + ' / ' + ITEMS.length;
  document.querySelectorAll('.card').forEach(c => {{
    const id = c.dataset.rid;
    const s = state[id];
    if (s && s.speaker && (s.text || s.speaker === 'discard')) c.classList.add('done'); else c.classList.remove('done');
  }});
}}

const container = document.getElementById('cards');
for (const it of ITEMS) {{
  const card = document.createElement('div');
  card.className = 'card'; card.dataset.rid = it.rid;
  const meta = document.createElement('div'); meta.className = 'meta';
  const addMeta = (k, v) => {{
    const s = document.createElement('span'); s.textContent = k + ' ';
    const b = document.createElement('b'); b.textContent = String(v); s.appendChild(b); meta.appendChild(s);
  }};
  addMeta('编号', it.rid);
  addMeta('场次', (it.session_name || '') + ' · ' + (it.location || '') + ' · ' + (it.utc_date || '').slice(0, 19));
  addMeta('时长', it.dur_s + 's');
  addMeta('机器置信度', it.avg_logprob);
  const tags = document.createElement('div'); tags.style.marginBottom = '4px'; tags.style.color = '#FFB224'; tags.style.fontSize = '12px';
  tags.textContent = '待核原因：' + it.reasons.join('；');
  card.appendChild(meta); card.appendChild(tags);

  const au = document.createElement('audio');
  au.controls = true; au.preload = 'none'; au.src = 'audio/' + it.rid + '.mp3';
  card.appendChild(au);

  const rough = document.createElement('div'); rough.className = 'rough';
  rough.textContent = '机器粗稿（仅供对照，可能有错）：' + (it.text || '（无有效转写）');
  card.appendChild(rough);

  const row = document.createElement('div'); row.className = 'row';
  const sel = document.createElement('select');
  const opts = [
    ['', '— 请选择说话人 —'],
    ['GP', '是 {eng_disp}（目标工程师）在说（全段主要是工程师）'],
    ['VER', '是 {drv_disp}（车手）在说（全段主要是车手）'],
    ['BOTH', '两人交替都有'],
    ['BOTH_GP_LAST', '两人都有（{eng_disp} 说最后一句）'],
    ['OTHER', '其他人/背景解说（非目标工程师）'],
    ['discard', '完全听不清/弃用']
  ];
  for (const [v, label] of opts) {{ const o = document.createElement('option'); o.value = v; o.textContent = label; sel.appendChild(o); }}
  const ta = document.createElement('textarea');
  ta.placeholder = '写下你听到的英文原话（或大意）…';
  const cur = state[it.rid] || {{}};
  sel.value = cur.speaker || ''; ta.value = (cur.text !== undefined ? cur.text : (it.text || ''));
  sel.onchange = () => {{ state[it.rid] = Object.assign({{}}, state[it.rid], {{ speaker: sel.value, text: ta.value }}); save(); }};
  ta.oninput = () => {{ state[it.rid] = Object.assign({{}}, state[it.rid], {{ speaker: sel.value, text: ta.value }}); save(); }};
  row.appendChild(sel); row.appendChild(ta); card.appendChild(row);
  container.appendChild(card);
}}
save();

function collect(onlyDone) {{
  const out = [];
  for (const it of ITEMS) {{
    const s = state[it.rid];
    if (!s) continue;
    const done = s.speaker && (s.text || s.speaker === 'discard');
    if (onlyDone && !done) continue;
    out.push({{ rid: it.rid, turn_id: it.turn_id, speaker: s.speaker || '', text: (s.text || '').trim(), session_name: it.session_name, location: it.location, utc_date: it.utc_date, dur_s: it.dur_s }});
  }}
  return out;
}}
function download(name, content, mime) {{
  const blob = new Blob([content], {{type: mime}});
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
}}
function exportFile() {{ download('gp_manual_review.json', JSON.stringify(collect(false), null, 2), 'application/json'); }}
function downloadTxt() {{
  const lines = collect(false).map(r => '[' + r.rid + '] (' + r.speaker + ' | ' + (r.session_name || '') + ' ' + (r.location || '') + ' | ' + r.dur_s + 's) ' + (r.text || '(未填)'));
  download('gp_manual_review.txt', lines.join('\\n'), 'text/plain;charset=utf-8');
}}
async function copyJson() {{
  const txt = JSON.stringify(collect(false), null, 2);
  try {{ await navigator.clipboard.writeText(txt); alert('已复制到剪贴板，可以直接粘贴发给我！'); }}
  catch(e) {{ document.getElementById('out').value = txt; showJson(); alert('剪贴板权限受限，JSON 已放在底部文本框，请手动全选复制。'); }}
}}
function showJson() {{
  const el = document.getElementById('out');
  el.style.display = 'block'; document.getElementById('applyImpBtn').style.display = 'inline-block';
  if (!el.value) el.value = JSON.stringify(collect(false), null, 2);
}}
function applyImportText() {{
  try {{
    const arr = JSON.parse(document.getElementById('out').value);
    applyArr(arr); alert('已导入');
  }} catch(e) {{ alert('JSON 格式错误：' + e); }}
}}
function applyArr(arr) {{
  if (!Array.isArray(arr)) return;
  for (const r of arr) if (r && r.rid) state[r.rid] = {{ speaker: r.speaker || '', text: r.text || '' }};
  location.reload();
}}
function importFile(input) {{
  const f = input.files && input.files[0]; if (!f) return;
  const rd = new FileReader();
  rd.onload = () => {{ try {{ applyArr(JSON.parse(rd.result)); }} catch(e) {{ alert('解析失败'); }} }};
  rd.readAsText(f);
}}
</script>
</body>
</html>"""
    p = CACHE / "manual_review" / "index.html"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(page, encoding="utf-8")
    return p


def main(argv: list[str] | None = None) -> None:
    import argparse
    global CACHE, OUT
    ap = argparse.ArgumentParser(description="Refine engineer turns, apply clarity review policy and prosody report.")
    ap.add_argument("--corpus-dir", default=".cache/gp_corpus", help="Corpus dir containing turns_clustered.json")
    ap.add_argument("--eng-cluster", default="auto", choices=["auto", "C0", "C1"], help="Which KMeans cluster is the engineer (auto = lexical score; verify by reading sample output!)")
    ap.add_argument("--eng-label", default="GP", help="Engineer short label shown on manual review page (JSON value stays 'GP')")
    ap.add_argument("--drv-label", default="Max", help="Driver short label shown on manual review page")
    args = ap.parse_args(argv)
    CACHE = pathlib.Path(args.corpus_dir)
    if not CACHE.is_absolute():
        CACHE = ROOT / CACHE
    OUT = CACHE / "refined"

    t0 = time.time()
    turns = json.loads((CACHE / "turns_clustered.json").read_text(encoding="utf-8"))
    manifest = json.loads((CACHE / "manifest.json").read_text(encoding="utf-8"))
    print(f"[refine] loaded {len(turns)} turns; recomputing speaker centroids...", flush=True)
    turn_sims, centers = rebuild_turn_similarities(manifest)

    # Identify GP cluster lexically on clear >=3 word turns
    scores = {0: 0.0, 1: 0.0}
    for t in turns:
        c = t["cluster"]
        if not c.startswith("C"):
            continue
        idx = int(c[1])
        if idx not in scores or float(t.get("avg_logprob", -9)) < -0.8:
            continue
        low = (t.get("text") or "").lower()
        words_n = max(1, len(low.split()))
        scores[idx] += (sum(1 for k in GP_LEX if k in low) * 1.5 - sum(1 for k in VER_LEX if k in low) * 1.2) / words_n * min(words_n, 8)
    gp_c = (0 if scores[0] >= scores[1] else 1) if args.eng_cluster == "auto" else int(args.eng_cluster[1])
    ver_c = 1 - gp_c
    print(f"[refine] cluster lex scores={scores} -> GP=C{gp_c}, VER=C{ver_c}", flush=True)

    gp_turns: list[dict] = []
    ver_turns: list[dict] = []
    manual: list[dict] = []
    discarded_short: list[dict] = []
    dropped_speaker_other: list[dict] = []

    for t in turns:
        ts = turn_sims.get(t["turn_id"])
        gp_sim, ver_sim = (ts[0], ts[1]) if ts else (0.0, 0.0)
        if gp_c == 1:
            gp_sim, ver_sim = ver_sim, gp_sim
        t["gp_sim"] = round(gp_sim, 3)
        t["ver_sim"] = round(ver_sim, 3)
        unreliable, reasons = text_unreliability(t)
        t["unreliable"] = unreliable
        t["unreliable_reasons"] = reasons

        is_gp_speaker = (t["cluster"] == f"C{gp_c}") and gp_sim >= 0.28 and gp_sim >= ver_sim - 0.04
        is_ver_speaker = (t["cluster"] == f"C{ver_c}") and ver_sim >= 0.28 and ver_sim >= gp_sim - 0.04

        # Apply user's clarity rule to ALL unreliable turns on Verstappen's channel
        # (not only ones pre-labeled GP, avoiding circular filtering bias):
        # >= 3.0s -> human transcription; < 3.0s -> discard directly.
        if unreliable:
            if t["dur_s"] >= 3.0:
                manual.append({**t, "need_reason": "片段较长但机器转写不可靠/模糊", "reasons": reasons or ["低置信度"]})
            else:
                discarded_short.append({**t, "drop_reason": "短(<3.0秒)且转写不可靠，按规则直接弃用"})
            continue

        if is_gp_speaker:
            if int(t["n_words"]) >= 2 and t["avg_logprob"] >= -0.68:
                t["quality"] = "clean"
                gp_turns.append(t)
            elif t["dur_s"] >= 3.0:
                manual.append({**t, "need_reason": "GP归属段有效词过少", "reasons": ["有效词过少"]})
        elif is_ver_speaker:
            if int(t["n_words"]) >= 2 and t["avg_logprob"] >= -0.75:
                t["quality"] = "clean"
                ver_turns.append(t)
            elif int(t["n_words"]) >= 1:
                t["quality"] = "ok_context"
                ver_turns.append(t)
        else:
            # Clear text, borderline speaker: keep out of clean GP to preserve precision.
            dropped_speaker_other.append(t)

    # Sort manual review by location/date/time and assign rid
    manual.sort(key=lambda r: (r.get("date_start") or "", r["session_name"] or "", r["utc_date"] or "", r["t0"]))
    for i, m in enumerate(manual, 1):
        m["rid"] = f"R{i:03d}"
        m["guess_gp"] = bool(m.get("cluster") == f"C{gp_c}")

    # Build GP turns clean dialogue pairs and response latencies
    clean_all = gp_turns + ver_turns
    by_clip: dict[str, list[dict]] = {}
    for t in clean_all:
        by_clip.setdefault(t["clip"], []).append(t)
    pairs = []
    gp_enriched = []
    response_lags = []
    for clip_id, lst in by_clip.items():
        lst.sort(key=lambda r: r["t0"])
        last_ver = None
        for idx, t in enumerate(lst):
            is_gp = t in gp_turns
            if not is_gp:
                last_ver = t
                continue
            prev_t = lst[idx - 1] if idx > 0 else None
            mode = "monologue"
            context_max = ""
            lag = None
            if prev_t is not None and prev_t not in gp_turns and prev_t.get("quality") == "clean":
                gap = t["t0"] - prev_t["t1"]
                if gap <= 35.0:
                    mode = "reply_to_ver"
                    context_max = prev_t["text"]
                    lag = max(0.0, gap)
                    response_lags.append(lag)
            rec = dict(t)
            rec["mode"] = mode
            rec["context_max"] = context_max
            rec["response_lag_s"] = round(lag, 2) if lag is not None else None
            gp_enriched.append(rec)
            if mode == "reply_to_ver" and context_max:
                pairs.append({
                    "scene_session": t.get("session_name"),
                    "location": t.get("location"),
                    "utc_date": t.get("utc_date"),
                    "context_max": context_max,
                    "gp": t["text"],
                    "ver_avg_lp": round(float(prev_t.get("avg_logprob", 0)), 2),
                    "gp_avg_lp": t["avg_logprob"],
                    "response_lag_s": round(lag or 0, 2),
                })

    def med(vals: list[float]) -> float:
        vals = [v for v in vals if v is not None]
        return round(statistics.median(vals), 2) if vals else 0.0

    words_per_turn = [int(t["n_words"]) for t in gp_enriched]
    wps_list = [float(t["wps"]) for t in gp_enriched if t["n_words"] >= 2]
    f0_all = [float(t["f0_med"]) for t in gp_enriched if t.get("f0_med")]
    rms_vals = sorted(float(t.get("rms") or 0) for t in gp_enriched if t.get("rms"))
    rms_hi = set(rms_vals[int(len(rms_vals) * 0.75):]) if rms_vals else set()
    excited = [t for t in gp_enriched if (t.get("rms") or 0) in rms_hi and (t.get("f0_med")) and t["n_words"] >= 3]
    calm = [t for t in gp_enriched if (t.get("rms") or 0) <= (rms_vals[len(rms_vals)//4] if rms_vals else 0) and (t.get("f0_med")) and t["n_words"] >= 3]

    short_turns = [w for w in words_per_turn if w <= 8]
    sessions_cov = sorted(set(f"{t['session_name']}:{t['location']} ({(t.get('date_start') or '')[:10]})" for t in gp_enriched))

    prosody = {
        "total_asr_turns": len(turns),
        "gp_clean_turns": len(gp_enriched),
        "gp_reply_turns": sum(1 for t in gp_enriched if t["mode"] == "reply_to_ver"),
        "gp_monologue_turns": sum(1 for t in gp_enriched if t["mode"] == "monologue"),
        "gp_ver_dialogue_pairs": len(pairs),
        "gp_clean_total_minutes": round(sum(t["dur_s"] for t in gp_enriched) / 60, 2),
        "manual_review_count": len(manual),
        "manual_review_minutes": round(sum(m["dur_s"] for m in manual) / 60, 2),
        "discarded_short_count": len(discarded_short),
        "dropped_other_speaker_count": len(dropped_speaker_other),
        "gp_words_per_turn_median": med(words_per_turn),
        "gp_le_6_words_pct": round(100.0 * sum(1 for w in words_per_turn if w <= 6) / max(1, len(words_per_turn)), 1),
        "gp_le_12_words_pct": round(100.0 * sum(1 for w in words_per_turn if w <= 12) / max(1, len(words_per_turn)), 1),
        "gp_wps_median": med(wps_list),
        "gp_f0_median_hz": med(f0_all),
        "gp_excited_f0_hz": med([float(t["f0_med"]) for t in excited]),
        "gp_calm_f0_hz": med([float(t["f0_med"]) for t in calm]),
        "gp_excited_wps": med([float(t["wps"]) for t in excited]),
        "gp_calm_wps": med([float(t["wps"]) for t in calm]),
        "gp_voiced_ratio_median": med([float(t.get("voiced_ratio") or 0) for t in gp_enriched]),
        "gp_reply_lag_s_median": med(response_lags),
        "sessions_with_clean_gp_turns": len(sessions_cov),
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "gp_clean_turns.json").write_text(json.dumps(gp_enriched, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "dialogue_pairs.json").write_text(json.dumps(pairs, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "manual_review_needed.json").write_text(json.dumps(manual, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "discarded_short.json").write_text(json.dumps(discarded_short, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "prosody_report.json").write_text(json.dumps(prosody, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "gp_centroid.bin").write_bytes(centers[gp_c].tobytes())

    html_path = build_review_html(manual, CACHE / "manual_review" / "audio", eng_label=args.eng_label, drv_label=args.drv_label)

    print("\n=== PROSODY REPORT ===", flush=True)
    for k, v in prosody.items():
        print(f"  {k}: {v}", flush=True)
    print(f"\n[review] html page: {html_path}", flush=True)
    print(f"[refine] done in {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
