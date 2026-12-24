"""Diarize and transcribe GP / Verstappen team radio clips and extract prosody.

Pipeline (all local, no external API keys):
1. Decode MP3 to 16 kHz mono via PyAV.
2. Silero VAD speech segmentation (via faster-whisper's bundled VAD).
3. Speaker embeddings (3D-Speaker CAM++ ONNX) per VAD segment.
4. Global cosine KMeans (k=2) over VAD segments to find the two dominant voices.
   Segments far from both centroids are marked OTHER/UNCERTAIN.
5. Merge adjacent same-speaker segments across short silences into turns.
6. Transcribe each turn separately with local faster-whisper small int8.
7. Extract prosodic features per turn (speech rate, pause ratio, pitch stats, loudness).

Usage:
    .venv/Scripts/python.exe -u tools/gp_style/build_dataset.py
"""
from __future__ import annotations

import json
import math
import pathlib
import sys
import time

import av
import numpy as np
import onnxruntime as ort
from faster_whisper import WhisperModel
from faster_whisper.vad import VadOptions, get_speech_timestamps

for _s in (sys.stdout, sys.stderr):
    if hasattr(_s, "reconfigure"):
        _s.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "gp_corpus"
SR = 16000

INITIAL_PROMPT = (
    "F1 team radio between engineer GP Gianpiero Lambiase and driver Max Verstappen, Red Bull Racing. "
    "Vocabulary: box box, box, copy, understood, okay, yep, yeah, mate, push, push now, undercut, overcut, "
    "DRS, DRS available, DRS enabled, ERS, VSC, virtual safety car, safety car, SC, pit entry, pit lane, "
    "soft, medium, hard, inters, wets, C3, C4, C5, tyre, tyres, deg, graining, blistering, stint, window, "
    "gap, interval, P1, P2, P3, lap time, sector 1, sector 2, sector 3, delta, brake balance, diff, "
    "battery, harvest, deployment, SOC, SO, mode, strat, lift and coast, cool the brakes, traffic, "
    "track limits, penalty, five second penalty, ten second penalty, investigation, Norris, Piastri, "
    "Leclerc, Hamilton, Russell, Tsunoda, Hadjar, Lawson, Alonso, Stroll, Gasly, Sainz, Albon, Ocon, Bearman, Antonelli, Hulkenberg, Bortoleto, Colapinto. "
    "GP often says: Copy. Understood. Box box. Push. Stay calm. We are checking. Leave it to us."
)


def decode_16k(path: pathlib.Path) -> np.ndarray:
    container = av.open(str(path))
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
    chunks: list[np.ndarray] = []
    for frame in container.decode(audio=0):
        for rf in resampler.resample(frame):
            chunks.append(rf.to_ndarray().astype(np.float32).reshape(-1) / 32768.0)
    for rf in resampler.resample(None):
        chunks.append(rf.to_ndarray().astype(np.float32).reshape(-1) / 32768.0)
    container.close()
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks)


def _hz_to_mel(hz: np.ndarray) -> np.ndarray:
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(m: np.ndarray) -> np.ndarray:
    return 700.0 * (10.0 ** (m / 2595.0) - 1.0)


class Fbank:
    def __init__(self, nfilt: int = 80) -> None:
        nfft = 512
        self.fl = 400
        self.fs = 160
        mels = np.linspace(_hz_to_mel(np.array(20.0)), _hz_to_mel(np.array(7600.0)), nfilt + 2)
        bins = _mel_to_hz(mels)
        freqs = np.arange(nfft // 2 + 1) * (SR / nfft)
        fb = np.zeros((nfilt, nfft // 2 + 1), dtype=np.float32)
        for i in range(nfilt):
            lo, ce, hi = bins[i], bins[i + 1], bins[i + 2]
            up = (freqs - lo) / (ce - lo + 1e-10)
            down = (hi - freqs) / (hi - ce + 1e-10)
            fb[i] = np.maximum(0.0, np.minimum(up, down))
        self.fb = fb
        self.win = np.hanning(self.fl).astype(np.float32)
        self.nfft = nfft

    def __call__(self, y: np.ndarray) -> np.ndarray:
        if len(y) < self.fl:
            y = np.pad(y, (0, self.fl - len(y)))
        yp = np.concatenate([[y[0]], y[1:] - 0.97 * y[:-1]])
        nframes = max(1, 1 + (len(yp) - self.fl) // self.fs)
        padded = np.pad(yp, (0, self.fl + self.nfft + self.fs * nframes))
        idx = np.arange(self.fl)[None, :] + self.fs * np.arange(nframes)[:, None]
        frames = padded[idx] * self.win[None, :]
        spec = np.abs(np.fft.rfft(frames, n=self.nfft, axis=1)) ** 2
        feat = np.log(np.maximum(spec @ self.fb.T, 1e-10)).astype(np.float32)
        feat -= np.mean(feat, axis=0, keepdims=True)
        return feat[None, :, :]


def embed(ort_sess: ort.InferenceSession, fb: Fbank, y: np.ndarray) -> np.ndarray:
    if len(y) < 1600:
        y = np.pad(y, (0, 1600 - len(y)))
    out = ort_sess.run(None, {"x": fb(y)})[0].reshape(-1)
    n = np.linalg.norm(out) or 1.0
    return (out / n).astype(np.float32)


def kmeans_cosine(X: np.ndarray, k: int = 2, restarts: int = 20, iters: int = 60, seed: int = 42) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    best_labels = None
    best_c = None
    best_obj = -1e9
    for _ in range(restarts):
        # k-means++ style seeding on normalized vectors
        idx0 = int(rng.integers(len(X)))
        centers = [X[idx0]]
        for _j in range(1, k):
            d = 1.0 - np.max(np.stack([X @ c for c in centers]), axis=0)
            probs = np.maximum(d, 0.0) ** 2
            if probs.sum() <= 0:
                c2 = X[int(rng.integers(len(X)))]
            else:
                c2 = X[int(rng.choice(len(X), p=probs / probs.sum()))]
            centers.append(c2)
        C = np.stack(centers)
        labels = np.zeros(len(X), dtype=int)
        for _it in range(iters):
            sims = X @ C.T
            new_labels = np.argmax(sims, axis=1)
            newC = np.zeros_like(C)
            for j in range(k):
                m = new_labels == j
                if np.any(m):
                    c = X[m].mean(axis=0)
                    newC[j] = c / (np.linalg.norm(c) or 1.0)
                else:
                    newC[j] = C[j]
            if np.array_equal(new_labels, labels) and _it > 0:
                C = newC
                break
            labels = new_labels
            C = newC
        obj = float(np.sum(np.max(X @ C.T, axis=1)))
        if obj > best_obj:
            best_obj = obj
            best_labels = labels
            best_c = C
    return best_labels, best_c


def pitch_and_energy(y: np.ndarray, sr: int = SR) -> dict:
    """Estimate F0 stats (75-300 Hz autocorrelation) and RMS loudness on frames."""
    fl = int(0.03 * sr)
    fs = int(0.01 * sr)
    if len(y) < fl:
        return {"f0_med": None, "f0_std": None, "rms": 0.0, "voiced_ratio": 0.0}
    n = 1 + (len(y) - fl) // fs
    idx = np.arange(fl)[None, :] + fs * np.arange(n)[:, None]
    frames = y[idx] * np.hanning(fl)[None, :]
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    active = rms > max(0.008, float(np.percentile(rms, 60)) * 0.35)
    if not np.any(active):
        return {"f0_med": None, "f0_std": None, "rms": float(np.sqrt(np.mean(y ** 2))), "voiced_ratio": 0.0}
    # Autocorrelation via FFT
    nfft = 2048
    spec = np.fft.rfft(frames[active], n=nfft, axis=1)
    ac = np.fft.irfft(np.abs(spec) ** 2, n=nfft, axis=1)[:, :fl]
    ac = ac / (ac[:, :1] + 1e-9)
    min_lag = int(sr / 300)
    max_lag = min(fl - 1, int(sr / 75))
    seg = ac[:, min_lag:max_lag]
    lags = np.argmax(seg, axis=1) + min_lag
    strength = np.max(seg, axis=1)
    voiced = strength > 0.45
    f0s = sr / lags[voiced] if np.any(voiced) else np.array([])
    med = float(np.median(f0s)) if len(f0s) else None
    std = float(np.std(f0s)) if len(f0s) else None
    return {
        "f0_med": round(med, 1) if med else None,
        "f0_std": round(std, 1) if std else None,
        "rms": round(float(np.mean(rms[active])), 4),
        "voiced_ratio": round(float(np.sum(active) / n), 3),
    }


def ensure_campplus(explicit: str | None = None) -> pathlib.Path:
    """Locate CAM++ speaker embedding ONNX; download to workspace cache if missing."""
    import urllib.request
    candidates = []
    if explicit:
        candidates.append(pathlib.Path(explicit))
    candidates.extend([
        CACHE / "models" / "campplus.onnx",
        ROOT / ".cache" / "gp_corpus" / "models" / "campplus.onnx",
    ])
    for p in candidates:
        if p.is_absolute() and p.exists() and p.stat().st_size > 1_000_000:
            return p
    dest = candidates[0] if candidates[0].is_absolute() else ROOT / candidates[0]
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
    print(f"[model] downloading CAM++ speaker model to {dest} ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        dest.write_bytes(resp.read())
    return dest


def main(argv: list[str] | None = None) -> None:
    import argparse
    global CACHE
    ap = argparse.ArgumentParser(description="Diarize + transcribe + prosody-profile F1 team radio MP3s.")
    ap.add_argument("--corpus-dir", default=".cache/gp_corpus", help="Corpus dir containing manifest.json and audio/")
    ap.add_argument("--engineer-name", default="GP Gianpiero Lambiase", help="Engineer name for ASR prompt context")
    ap.add_argument("--driver-name", default="Max Verstappen", help="Driver name for ASR prompt context")
    ap.add_argument("--team-name", default="Red Bull Racing", help="Team name for ASR prompt context")
    ap.add_argument("--whisper-dir", default="models/whisper", help="Local faster-whisper model dir")
    ap.add_argument("--campplus-model", default=None, help="Optional path to campplus.onnx speaker model")
    ap.add_argument("--cpu-threads", type=int, default=8, help="CPU threads for local ASR (default 8)")
    args = ap.parse_args(argv)

    CACHE = pathlib.Path(args.corpus_dir)
    if not CACHE.is_absolute():
        CACHE = ROOT / CACHE
    campplus_path = ensure_campplus(args.campplus_model)
    whisper_dir = pathlib.Path(args.whisper_dir)
    if not whisper_dir.is_absolute():
        whisper_dir = ROOT / whisper_dir
    initial_prompt = (
        f"F1 team radio between engineer {args.engineer_name} and driver {args.driver_name}, {args.team_name}. "
        "Vocabulary: box box, box, copy, understood, okay, yep, yeah, mate, push, push now, undercut, overcut, "
        "DRS, DRS available, ERS, VSC, virtual safety car, safety car, pit entry, pit lane, soft, medium, hard, "
        "tyre, tyres, deg, graining, blistering, stint, window, gap, P1, P2, P3, lap time, sector, delta, "
        "brake balance, battery, deployment, mode, traffic, track limits, penalty, investigation, "
        "Copy, Understood, Box box, Push, Stay calm, We are checking, Leave it to us."
    )
    t0 = time.time()
    manifest = json.loads((CACHE / "manifest.json").read_text(encoding="utf-8"))
    meta_by_key = {}
    for item in manifest:
        for idx, c in enumerate(sorted(item["clips"], key=lambda c: c["date"])):
            fname = c["recording_url"].rsplit("/", 1)[-1].split("?")[0]
            meta_by_key[f"{item['session_key']}_{idx:03d}_{fname}"] = (item, c)

    ort_sess = ort.InferenceSession(str(campplus_path), providers=["CPUExecutionProvider"])
    fb = Fbank(80)
    vad_opts = VadOptions(
        threshold=0.5,
        neg_threshold=0.35,
        min_speech_duration_ms=180,
        max_speech_duration_s=20.0,
        min_silence_duration_ms=320,
        speech_pad_ms=100,
    )

    clips = sorted(CACHE.glob("audio/*/*.mp3"))
    print(f"[vad] processing {len(clips)} clips", flush=True)
    segments: list[dict] = []
    clip_audio: dict[str, np.ndarray] = {}
    skipped_meta = 0
    for ci, mp3 in enumerate(clips, 1):
        key = mp3.name
        y = decode_16k(mp3)
        if len(y) < SR * 0.3:
            continue
        clip_audio[key] = y
        if key not in meta_by_key:
            # Sprint parts not in earlier manifest? rebuild fallback from path
            sdir = mp3.parent.name  # SessionType_sessionkey
            parts = sdir.split("_")
            skey = int(parts[-1])
            m_item = next((it for it in manifest if it["session_key"] == skey), None)
            m_clip = None
            if m_item:
                # match by recording filename substring
                target = mp3.name.split("_", 1)[1] if "_" in mp3.name else mp3.name
                for c in m_item["clips"]:
                    if c["recording_url"].endswith(target):
                        m_clip = c
                        break
            if m_item and m_clip:
                meta_by_key[key] = (m_item, m_clip)
            else:
                skipped_meta += 1
                meta_by_key[key] = ({"session_key": skey, "session_name": sdir.rsplit("_", 1)[0], "location": sdir}, {"date": ""})
        m_item, m_clip = meta_by_key[key]
        ts = get_speech_timestamps(y, vad_opts, sampling_rate=SR)
        for seg in ts:
            s = max(0, int(seg["start"]))
            e = min(len(y), int(seg["end"]))
            if e - s < 0.15 * SR:
                continue
            dur = (e - s) / SR
            chunk_y = y[s:e]
            # For long VAD segments (>6s) split into ~3s overlapping-free windows for pure speaker embedding
            if dur > 6.0:
                nsub = max(2, int(math.ceil(dur / 3.5)))
                bounds = np.linspace(s, e, nsub + 1).astype(int)
                for bi in range(nsub):
                    bs, be = int(bounds[bi]), int(bounds[bi + 1])
                    sub_y = y[bs:be]
                    if len(sub_y) < 0.4 * SR:
                        continue
                    emb = embed(ort_sess, fb, sub_y)
                    segments.append({
                        "key": key, "clip_path": str(mp3.relative_to(ROOT)), "s": bs, "e": be,
                        "t0": bs / SR, "t1": be / SR, "emb": emb,
                    })
            else:
                emb = embed(ort_sess, fb, chunk_y)
                segments.append({
                    "key": key, "clip_path": str(mp3.relative_to(ROOT)), "s": s, "e": e,
                    "t0": s / SR, "t1": e / SR, "emb": emb,
                })
        if ci % 20 == 0 or ci == len(clips):
            print(f"[vad] {ci}/{len(clips)} clips, {len(segments)} speech segments, elapsed={time.time()-t0:.0f}s", flush=True)

    print(f"[kmeans] clustering {len(segments)} segments", flush=True)
    # Use segments >= 1.2s and with decent energy for centroid estimation so short interjections don't blur centroids
    fit_idx = [i for i, s in enumerate(segments) if (s["t1"] - s["t0"]) >= 1.2]
    Xfit = np.stack([segments[i]["emb"] for i in fit_idx])
    labels_fit, centers = kmeans_cosine(Xfit, k=2, restarts=30, seed=7)
    # Also compute cluster spread & assign all segments
    Xall = np.stack([s["emb"] for s in segments])
    sims = Xall @ centers.T
    assign = np.argmax(sims, axis=1)
    max_sim = np.max(sims, axis=1)

    # Sort clusters by total speech duration desc -> cluster 0 = largest (probably VER or GP)
    dur_by_c = [sum(segments[i]["t1"] - segments[i]["t0"] for i in range(len(segments)) if assign[i] == c) for c in range(2)]
    print(f"[kmeans] dur_by_c={dur_by_c}, centers_cos_sim={float(centers[0] @ centers[1]):.3f}", flush=True)

    # Whisper transcription of preliminary per-cluster representative samples to label GP vs VER robustly
    print("[asr] loading local faster-whisper", flush=True)
    model = WhisperModel(str(whisper_dir), device="cpu", compute_type="int8", cpu_threads=args.cpu_threads)

    # Merge adjacent same-cluster segments within same clip and gap < 0.75s into turns
    turns_raw: list[dict] = []
    # group segments by clip
    by_clip: dict[str, list[int]] = {}
    for i, s in enumerate(segments):
        by_clip.setdefault(s["key"], []).append(i)
    for key in sorted(by_clip):
        idxs = sorted(by_clip[key], key=lambda i: segments[i]["t0"])
        cur = None
        for i in idxs:
            s = segments[i]
            c = int(assign[i])
            sim = float(max_sim[i])
            role = f"C{c}"
            if sim < 0.18:
                # too far from either centroid -> keep separate to avoid mis-merging
                role = f"OTHER_{i}"
            if cur is not None and cur["role"] == role and role.startswith("C") and (s["t0"] - cur["t1"]) <= 0.75 and (s["t1"] - cur["t0"]) <= 30.0:
                cur["e"] = s["e"]
                cur["t1"] = s["t1"]
                cur["segs"].append(i)
            else:
                cur = {
                    "key": key, "clip_path": s["clip_path"], "s": s["s"], "e": s["e"],
                    "t0": s["t0"], "t1": s["t1"], "role": role, "segs": [i],
                }
                turns_raw.append(cur)

    # Transcribe every turn (save progress incrementally)
    out_dir = CACHE / "turns_parts"
    out_dir.mkdir(parents=True, exist_ok=True)
    all_turns: list[dict] = []
    n_total = len(turns_raw)
    print(f"[asr] transcribing {n_total} candidate turns", flush=True)
    for ti, t in enumerate(turns_raw, 1):
        tkey = f"{t['key']}_{int(round(t['t0']*100))}_{int(round(t['t1']*100))}_{t['role']}.json"
        p = out_dir / tkey
        if p.exists():
            try:
                all_turns.append(json.loads(p.read_text(encoding="utf-8")))
                continue
            except Exception:  # noqa: BLE001
                pass
        y = clip_audio.get(t["key"])
        if y is None:
            y = decode_16k(ROOT / t["clip_path"])
            clip_audio[t["key"]] = y
        # pad slightly around turn for context
        ps = max(0, t["s"] - int(0.12 * SR))
        pe = min(len(y), t["e"] + int(0.12 * SR))
        audio = np.ascontiguousarray(y[ps:pe], dtype=np.float32)
        try:
            segs, info = model.transcribe(
                audio,
                language="en",
                beam_size=5,
                temperature=0.0,
                condition_on_previous_text=False,
                initial_prompt=initial_prompt,
                compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0,
                no_speech_threshold=0.6,
            )
            seg_list = list(segs)
            text = " ".join(sg.text.strip() for sg in seg_list).strip()
            avg_lp = float(np.mean([sg.avg_logprob for sg in seg_list])) if seg_list else -5.0
        except Exception as exc:  # noqa: BLE001
            text = ""
            avg_lp = -9.0
            print(f"[asr-err] {exc}", flush=True)
        feats = pitch_and_energy(audio)
        dur = t["t1"] - t["t0"]
        words = len(text.split())
        m_item, m_clip = meta_by_key.get(t["key"], ({}, {}))
        rec = {
            "turn_id": tkey[:-5],
            "clip": t["key"],
            "clip_path": t["clip_path"],
            "session_key": m_item.get("session_key"),
            "session_name": m_item.get("session_name"),
            "location": m_item.get("location"),
            "date_start": m_item.get("date_start"),
            "utc_date": m_clip.get("date", ""),
            "recording_url": m_clip.get("recording_url", ""),
            "t0": round(t["t0"], 3),
            "t1": round(t["t1"], 3),
            "dur_s": round(dur, 3),
            "cluster": t["role"],
            "text": text,
            "avg_logprob": round(avg_lp, 3),
            "n_words": words,
            "wps": round(words / max(dur, 0.2), 2),
            **feats,
        }
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        all_turns.append(rec)
        if ti % 25 == 0 or ti == n_total:
            print(f"[asr] {ti}/{n_total} turns done, elapsed={time.time()-t0:.0f}s", flush=True)

    (CACHE / "turns_clustered.json").write_text(json.dumps(all_turns, ensure_ascii=False, indent=2), encoding="utf-8")
    # Cluster summary
    for c in ("C0", "C1"):
        sub = [r for r in all_turns if r["cluster"] == c and r["n_words"] >= 3]
        tot_dur = sum(r["dur_s"] for r in sub)
        print(f"[summary] {c}: turns(>=3w)={len(sub)} dur_min={tot_dur/60:.2f} median_wps={np.median([r['wps'] for r in sub]) if sub else 0:.2f} median_f0={np.median([r['f0_med'] for r in sub if r['f0_med']]) if sub else 0:.1f}", flush=True)
        for r in sub[:25]:
            print(f"   [{c}] ({r['dur_s']:.1f}s, lp={r['avg_logprob']:.2f}) {r['text']}", flush=True)
    other = [r for r in all_turns if r["cluster"].startswith("OTHER")]
    print(f"[summary] OTHER segments: {len(other)}, sample texts:", [r["text"] for r in other if r["n_words"] >= 2][:20], flush=True)
    print("[done]", flush=True)


if __name__ == "__main__":
    main()
