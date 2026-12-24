"""Download the compact local speech models into this workspace only.

Sources are public Hugging Face mirrors (overridable via GRIDMIND_HF_MIRROR).
Large ONNX files use chunked parallel Range downloads with per-chunk resume so
throttled single-connection links do not stall for tens of minutes.
No files are written outside the project (chunks go to a temporary .chunks dir).

Run with the project's venv Python:
    .venv\\Scripts\\python.exe tools\\download_models.py [--male-only]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import pathlib
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRROR = os.environ.get("GRIDMIND_HF_MIRROR", "https://hf-mirror.com").rstrip("/")

# rel_url, rel_dest, expected bytes (None for small json configs)
MALE_FILES = [
    # Piper zh_CN male voice for GP-like baritone style (~63 MB)
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/chaowen/medium/zh_CN-chaowen-medium.onnx",
     "models/piper/zh_CN-chaowen-medium.onnx", 63_221_984),
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/chaowen/medium/zh_CN-chaowen-medium.onnx.json",
     "models/piper/zh_CN-chaowen-medium.onnx.json", None),
    # Piper British English male voice for English terms in GP style (~63 MB)
    ("rhasspy/piper-voices/resolve/main/en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium.onnx",
     "models/piper/en_GB-northern_english_male-medium.onnx", 63_221_984),
    ("rhasspy/piper-voices/resolve/main/en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium.onnx.json",
     "models/piper/en_GB-northern_english_male-medium.onnx.json", None),
]

FEMALE_AND_ASR_FILES = [
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx",
     "models/piper/zh_CN-huayan-medium.onnx", 63_201_294),
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx.json",
     "models/piper/zh_CN-huayan-medium.onnx.json", None),
    ("rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx",
     "models/piper/en_US-amy-medium.onnx", 63_221_984),
    ("rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
     "models/piper/en_US-amy-medium.onnx.json", None),
    ("Systran/faster-whisper-small/resolve/main/config.json", "models/whisper/config.json", None),
    ("Systran/faster-whisper-small/resolve/main/model.bin", "models/whisper/model.bin", 483_546_902),
    ("Systran/faster-whisper-small/resolve/main/tokenizer.json", "models/whisper/tokenizer.json", None),
    ("Systran/faster-whisper-small/resolve/main/vocabulary.txt", "models/whisper/vocabulary.txt", None),
]


def _get(url: str, timeout: float = 45.0, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"User-Agent": "GRIDMIND-model-installer/1.2", **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def probe_total_size(rel_url: str, bases: list[str]) -> tuple[str, int | None]:
    """Resolve a base URL that supports byte ranges and report exact total size."""
    last_err = ""
    for base in bases:
        url = f"{base}/{rel_url}"
        try:
            with _get(url, timeout=25, headers={"Range": "bytes=0-0"}) as resp:
                cr = resp.headers.get("Content-Range") or ""
                if "/" in cr:
                    return url, int(cr.rsplit("/", 1)[1])
                length = resp.headers.get("Content-Length")
                return url, int(length) if length and int(length) > 0 else None
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
    raise RuntimeError(f"无法连接模型下载源 {rel_url}: {last_err}")


def download_chunked(rel_url: str, dest: Path, expected: int | None, bases: list[str], workers: int = 8) -> None:
    url, probed = probe_total_size(rel_url, bases)
    total = expected or probed
    if total is None:
        # Small non-range endpoint fallback
        for base in bases:
            try:
                with _get(f"{base}/{rel_url}", timeout=45) as resp:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(resp.read())
                return
            except Exception:  # noqa: BLE001
                continue
        raise RuntimeError(f"下载失败 {rel_url}")
    if dest.exists() and dest.stat().st_size == total:
        print(f"[cached] {dest.relative_to(ROOT)}", flush=True)
        return

    chunks_dir = ROOT / ".cache" / "model_chunks" / (dest.stem + "_" + str(total))
    chunks_dir.mkdir(parents=True, exist_ok=True)
    n_parts = max(1, min(24, (total + 4 * 1024 * 1024 - 1) // (4 * 1024 * 1024)))
    part_size = (total + n_parts - 1) // n_parts
    jobs: list[tuple[int, int, int, Path]] = []
    for idx in range(n_parts):
        s = idx * part_size
        e = min(total - 1, s + part_size - 1)
        if s <= e:
            jobs.append((idx, s, e, chunks_dir / f"part_{idx:04d}.bin"))

    def fetch_part(job: tuple[int, int, int, Path]) -> int:
        idx, s, e, part_file = job
        want = e - s + 1
        if part_file.exists() and part_file.stat().st_size == want:
            return want
        for attempt in range(1, 7):
            try:
                with _get(url, timeout=45, headers={"Range": f"bytes={s}-{e}"}) as resp:
                    data = resp.read()
                if len(data) != want:
                    raise IOError(f"chunk {idx} size {len(data)} != {want}")
                part_file.write_bytes(data)
                return want
            except Exception as exc:  # noqa: BLE001
                if attempt == 6:
                    raise RuntimeError(f"分片 {idx} 下载失败: {exc}") from exc
                time.sleep(min(2 * attempt, 8))
        return 0

    t0 = time.time()
    done_bytes = 0
    done_parts = 0
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_part, j) for j in jobs]
        for fut in cf.as_completed(futs):
            done_bytes += fut.result()
            done_parts += 1
            pct = done_bytes * 100 // total
            elapsed = time.time() - t0
            speed_mb = done_bytes / 1e6 / max(elapsed, 0.1)
            print(f"[download] {dest.name}: {done_parts}/{len(jobs)} 片 ({pct}%, {speed_mb:.2f} MB/s)", flush=True)

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with open(tmp, "wb") as out:
        for _idx, _s, _e, pf in sorted(jobs, key=lambda x: x[0]):
            out.write(pf.read_bytes())
    if tmp.stat().st_size != total:
        raise IOError(f"合成大小不符: {tmp.stat().st_size} != {total}")
    tmp.replace(dest)
    shutil.rmtree(chunks_dir, ignore_errors=True)
    print(f"[ok] {dest.relative_to(ROOT)} ({total/1e6:.2f} MB)", flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download GRIDMIND local speech models into workspace.")
    ap.add_argument("--male-only", action="store_true", help="只下载 GP 风男声 Piper 模型（中文男声 + 英式男声）")
    ap.add_argument("--workers", type=int, default=8, help="大文件分段并发数（默认 8）")
    ap.add_argument("--source", default="", help="指定下载源（默认先 hf-mirror，失败自动回退 huggingface.co）")
    args = ap.parse_args(argv)

    bases = []
    if args.source:
        bases.append(args.source.rstrip("/"))
    bases.extend([MIRROR, "https://huggingface.co"])
    bases = list(dict.fromkeys(bases))

    # For parallel chunked files, order bases so the faster direct HF endpoint is tried first if
    # hf-mirror stalls single byte-range probes (hf-mirror is often slower on Xet chunks).
    chunk_bases = (["https://huggingface.co"] if not args.source else []) + bases

    files = list(MALE_FILES)
    if not args.male_only:
        files.extend(FEMALE_AND_ASR_FILES)

    failures = []
    for rel_url, rel_dest, expected in files:
        dest = ROOT / rel_dest
        try:
            if expected is not None and expected > 20 * 1024 * 1024:
                download_chunked(rel_url, dest, expected, chunk_bases, workers=max(2, min(16, args.workers)))
            else:
                # Small JSON configs: simple sequential fetch with mirror + fallback
                ok = False
                if dest.exists() and dest.stat().st_size > 200:
                    print(f"[cached] {rel_dest}", flush=True)
                    continue
                for b in bases:
                    try:
                        with _get(f"{b}/{rel_url}", timeout=45) as resp:
                            data = resp.read()
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(data)
                        print(f"[ok] {rel_dest}", flush=True)
                        ok = True
                        break
                    except Exception:  # noqa: BLE001
                        continue
                if not ok:
                    raise RuntimeError("配置 JSON 下载失败")
        except Exception as exc:  # noqa: BLE001
            failures.append((rel_dest, str(exc)))
            print(f"[FAILED] {rel_dest}: {exc}", flush=True)
    # Provision Chinese male pinyin/g2pW phonemizer resources inside workspace (no torch needed)
    try:
        if (ROOT / "models" / "piper" / "zh_CN-chaowen-medium.onnx").exists():
            ensure_chinese_phonemizer_resources(bases)
    except Exception as exc:  # noqa: BLE001
        failures.append(("g2pW phonemizer resources", str(exc)))
        print(f"[FAILED] g2pW resources: {exc}", flush=True)

    for rel_dest, error in failures:
        print(f"[FAILED] {rel_dest}: {error}")
    return 1 if failures else 0


def ensure_chinese_phonemizer_resources(bases: list[str]) -> None:
    """Download g2pW ONNX archive, lookup tables and BERT vocab into models/piper/_resources."""
    import re
    import tarfile
    import zipfile

    res_root = ROOT / "models" / "piper" / "_resources"
    g2pw_dir = res_root / "g2pW"
    bert_dir = res_root / "bert-base-chinese"
    g2pw_dir.mkdir(parents=True, exist_ok=True)
    bert_dir.mkdir(parents=True, exist_ok=True)

    needed_g2pw = [
        "g2pw.onnx", "config.py", "POLYPHONIC_CHARS.txt", "MONOPHONIC_CHARS.txt",
        "bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json", "bert-base-chinese_s2t_dict.txt",
    ]
    if not all((g2pw_dir / f).is_file() for f in needed_g2pw):
        print("[resource] Downloading g2pW archive (113 MB, parallel chunks)...", flush=True)
        dl_dir = ROOT / ".cache" / "g2pw_tar_dl"
        tgz = dl_dir / "g2pw.tar.gz"
        if not tgz.exists() or tgz.stat().st_size != 112991734:
            download_chunked(
                "datasets/rhasspy/piper-checkpoints/resolve/main/zh/zh_CN/_resources/g2pw.tar.gz",
                tgz, 112991734, ["https://huggingface.co", MIRROR], workers=10,
            )
        with tarfile.open(tgz, "r:gz") as tf:
            for m in tf.getmembers():
                if m.isfile():
                    name = pathlib.PurePosixPath(m.name).name
                    if name in needed_g2pw:
                        f = tf.extractfile(m)
                        if f:
                            (g2pw_dir / name).write_bytes(f.read())
        shutil.rmtree(dl_dir, ignore_errors=True)

    lookup_files = ("bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json", "bert-base-chinese_s2t_dict.txt")
    if not all((g2pw_dir / f).is_file() for f in lookup_files):
        # Fetch g2pw wheel from Aliyun/PyPI and extract ONLY lookup tables (no torch install)
        dl_w = ROOT / ".cache" / "g2pw_wheel"
        dl_w.mkdir(parents=True, exist_ok=True)
        whl = dl_w / "g2pw.whl"
        import json as _json
        import urllib.request as _ur
        wheel_url = ""
        for meta_url in ("https://mirrors.aliyun.com/pypi/simple/g2pw/", "https://pypi.org/pypi/g2pw/json"):
            try:
                if meta_url.endswith("/json"):
                    with _ur.urlopen(meta_url, timeout=25) as r:
                        data = _json.load(r)
                    urls = (data.get("urls") or [])
                    wheel_url = next((u["url"] for u in urls if u["filename"].endswith(".whl")), "")
                else:
                    with _ur.urlopen(meta_url, timeout=25) as r:
                        html = r.read().decode("utf-8", "replace")
                    hrefs = re.findall(r'href="([^"]+\.whl[^"]*)"', html)
                    if hrefs:
                        h = hrefs[-1].split("#", 1)[0]
                        wheel_url = h if h.startswith("http") else _ur.urljoin(meta_url, h)
                if wheel_url:
                    break
            except Exception:  # noqa: BLE001
                continue
        if wheel_url:
            with _ur.urlopen(wheel_url, timeout=90) as r:
                whl.write_bytes(r.read())
            with zipfile.ZipFile(whl) as zf:
                for name in zf.namelist():
                    base_name = pathlib.PurePosixPath(name).name
                    if base_name in lookup_files:
                        (g2pw_dir / base_name).write_bytes(zf.read(name))
        shutil.rmtree(dl_w, ignore_errors=True)

    # Local BERT tokenizer vocab so BertTokenizer.from_pretrained never hits network at runtime
    for fn in ("vocab.txt", "config.json", "tokenizer_config.json"):
        dest = bert_dir / fn
        if not dest.exists() or dest.stat().st_size < 50:
            for base in ("https://huggingface.co", MIRROR):
                url = f"{base}/google-bert/bert-base-chinese/resolve/main/{fn}"
                try:
                    with _get(url, timeout=30) as resp:
                        dest.write_bytes(resp.read())
                    break
                except Exception:  # noqa: BLE001
                    continue

    # Point g2pw config.py model_source to local workspace vocab folder
    cfg_p = g2pw_dir / "config.py"
    model_src_path = str(bert_dir.resolve()).replace("\\", "/")
    text = cfg_p.read_text(encoding="utf-8") if cfg_p.exists() else ""
    if "model_source" in text:
        text = re.sub(r"model_source\s*=.*", f'model_source = "{model_src_path}"', text)
    else:
        text += f'\nmodel_source = "{model_src_path}"\n'
    cfg_p.write_text(text, encoding="utf-8")

    missing = [f for f in needed_g2pw if not (g2pw_dir / f).is_file()]
    if missing or not (bert_dir / "vocab.txt").exists():
        raise RuntimeError(f"中文男声拼音资源仍缺文件: {missing}")
    print("[ok] 中文男声 g2pW 拼音资源已就绪（工作区内自包含，无需 torch）", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
