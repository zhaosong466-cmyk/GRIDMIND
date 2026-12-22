"""Download the compact local speech models into this workspace only.

Sources are public Hugging Face mirrors. No files are written outside the project.
Run with the project's venv Python:  .venv\\Scripts\\python.exe tools\\download_models.py
"""
from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRROR = os.environ.get("GRIDMIND_HF_MIRROR", "https://hf-mirror.com").rstrip("/")

FILES = [
    # Piper zh_CN female voice (~63 MB)
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx",
     "models/piper/zh_CN-huayan-medium.onnx", 63_201_294),
    ("rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx.json",
     "models/piper/zh_CN-huayan-medium.onnx.json", None),
    # Piper en_US female voice for intelligible English inside mixed-language speech (~63 MB)
    ("rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx",
     "models/piper/en_US-amy-medium.onnx", 63_221_984),
    ("rhasspy/piper-voices/resolve/main/en/en_US/amy/medium/en_US-amy-medium.onnx.json",
     "models/piper/en_US-amy-medium.onnx.json", None),
    # faster-whisper small multilingual, CTranslate2 int8 compatible (~484 MB)
    ("Systran/faster-whisper-small/resolve/main/config.json", "models/whisper/config.json", None),
    ("Systran/faster-whisper-small/resolve/main/model.bin", "models/whisper/model.bin", 483_546_902),
    ("Systran/faster-whisper-small/resolve/main/tokenizer.json", "models/whisper/tokenizer.json", None),
    ("Systran/faster-whisper-small/resolve/main/vocabulary.txt", "models/whisper/vocabulary.txt", None),
]


def fetch(rel_url: str, rel_dest: str, expected: int | None) -> None:
    dest = ROOT / rel_dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{MIRROR}/{rel_url}"
    for attempt in range(1, 9):
        try:
            existing = dest.stat().st_size if dest.exists() else 0
            headers = {"User-Agent": "GRIDMIND-model-installer/1.0"}
            if existing:
                headers["Range"] = f"bytes={existing}-"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=45) as resp:
                status = resp.status
                if existing and status == 206:
                    mode = "ab"
                else:
                    existing = 0
                    mode = "wb"
                total = expected
                length = resp.headers.get("Content-Length")
                if length and total is None:
                    total = existing + int(length)
                print(f"[download] {rel_dest}: {existing / 1e6:.1f} / {total / 1e6 if total else '?'} MB", flush=True)
                with open(dest, mode) as f:
                    last = time.monotonic()
                    got = existing
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
                        if time.monotonic() - last > 5:
                            pct = f" ({got * 100 / total:.0f}%)" if total else ""
                            print(f"[download] {rel_dest}: {got / 1e6:.1f} MB{pct}", flush=True)
                            last = time.monotonic()
            if expected is not None and dest.stat().st_size != expected:
                raise IOError(f"size mismatch: {dest.stat().st_size} != {expected}")
            print(f"[ok] {rel_dest} ({dest.stat().st_size / 1e6:.1f} MB)", flush=True)
            return
        except Exception as exc:
            print(f"[retry {attempt}/8] {rel_dest}: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(min(2 * attempt, 8))
    raise RuntimeError(f"Failed to download {rel_url}")


def main() -> int:
    failures = []
    for rel_url, rel_dest, expected in FILES:
        dest = ROOT / rel_dest
        if expected is not None and dest.exists() and dest.stat().st_size == expected:
            print(f"[cached] {rel_dest}", flush=True)
            continue
        try:
            fetch(rel_url, rel_dest, expected)
        except Exception as exc:
            failures.append((rel_dest, str(exc)))
    for rel_dest, error in failures:
        print(f"[FAILED] {rel_dest}: {error}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
