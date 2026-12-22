"""Resumable, chunked downloader for large workspace-local wheels/models.

Usage: python tools/fetch_wheel.py URL DEST [EXPECTED_BYTES]
Every connection is short-lived so a flaky link only costs one small chunk.
"""
from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CHUNK = 512 * 1024


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    url, dest = sys.argv[1], Path(sys.argv[2])
    expected = int(sys.argv[3]) if len(sys.argv) > 3 else None
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix(dest.suffix + ".part")
    if dest.exists() and (expected is None or dest.stat().st_size == expected):
        print(f"[cached] {dest} ({dest.stat().st_size})", flush=True)
        return 0
    # Check size / range support first.
    total = expected
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "GRIDMIND-installer/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            cl = r.headers.get("Content-Length")
            if cl and total is None:
                total = int(cl)
    except Exception as exc:
        print(f"[head] {type(exc).__name__}: {exc}", flush=True)
    pos = temp.stat().st_size if temp.exists() else 0
    if total is not None and pos > total:
        pos = 0
        temp.unlink(missing_ok=True)
    last_print = 0.0
    while total is None or pos < total:
        end = pos + CHUNK - 1 if total is None else min(pos + CHUNK - 1, total - 1)
        ok = False
        for attempt in range(1, 9):
            try:
                headers = {"User-Agent": "GRIDMIND-installer/1.0", "Range": f"bytes={pos}-{end}"}
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=25) as r:
                    data = r.read(end - pos + 1)
                    cr = r.headers.get("Content-Range", "")
                    if r.status == 206 and len(data) == end - pos + 1:
                        with open(temp, "ab") as f:
                            f.write(data)
                        pos += len(data)
                        ok = True
                        break
                    if r.status == 200 and pos == 0:
                        # Server ignored Range and returned the whole file.
                        if total is None:
                            total = len(data)
                        with open(temp, "wb") as f:
                            f.write(data)
                        pos = len(data)
                        ok = True
                        break
                    raise IOError(f"unexpected status {r.status}, len {len(data)}, range {cr!r}")
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and total is not None and pos >= total:
                    ok = True
                    break
                print(f"[retry {attempt}] at {pos}/{total}: HTTP {exc.code}", flush=True)
            except Exception as exc:
                print(f"[retry {attempt}] at {pos}/{total}: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(min(attempt * 1.5, 6))
        if not ok:
            print(f"[FAILED] {dest} at {pos}/{total}", flush=True)
            return 1
        now = time.time()
        if now - last_print > 2 or (total is not None and pos >= total):
            pct = f" {pos * 100 / total:.0f}%" if total else ""
            print(f"[download] {dest.name}: {pos / 1e6:.1f}/{total / 1e6 if total else '?'} MB{pct}", flush=True)
            last_print = now
    if total is None:
        print("[error] unknown total size", flush=True)
        return 1
    if pos != total:
        print(f"[error] incomplete {pos}/{total}", flush=True)
        return 1
    os.replace(temp, dest)
    print(f"[ok] {dest} ({pos} bytes)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
