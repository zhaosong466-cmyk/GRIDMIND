"""Fetch 2025 F1 Race + Qualifying team radio for Max Verstappen (driver #1).

Sources: OpenF1 API (metadata) and F1 official live-timing static MP3 URLs.
Raw audio and intermediate manifests stay in .cache/gp_corpus (gitignored).

Usage:
    .venv/Scripts/python.exe -u tools/gp_style/fetch_corpus.py
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[2]
CACHE = ROOT / ".cache" / "gp_corpus"
AUDIO_DIR = CACHE / "audio"
PARTS_DIR = CACHE / "parts"
BASE = "https://api.openf1.org/v1"
UA = "Mozilla/5.0 (GRIDMIND GP style research; local non-commercial)"
API_HOSTS = frozenset({"api.openf1.org"})
MEDIA_HOSTS = frozenset({"livetiming.formula1.com"})
# Hard caps: this tool only ever needs small JSON metadata pages and short radio MP3s.
MAX_API_BYTES = 8 * 1024 * 1024
MAX_MEDIA_BYTES = 10 * 1024 * 1024


def safe_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.quote(parts.path, safe="/%:@")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def check_allowed_url(url: str) -> None:
    """Refuse plaintext, credentialed or off-allowlist downloads."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password:
        raise ValueError(f"refusing non-HTTPS or credentialed URL: {parts.scheme}://{parts.netloc}")
    if parts.hostname not in API_HOSTS | MEDIA_HOSTS:
        raise ValueError(f"refusing off-allowlist host: {parts.hostname}")


def http_get(url: str, timeout: float = 25.0, retries: int = 5, max_bytes: int = MAX_API_BYTES) -> tuple[int, bytes, str]:
    url = safe_url(url)
    check_allowed_url(url)
    last_err = ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                declared = resp.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > max_bytes:
                    raise ValueError(f"response too large ({declared} > {max_bytes} bytes): {url[:100]}")
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    raise ValueError(f"response exceeded {max_bytes} bytes: {url[:100]}")
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, body, ctype
        except urllib.error.HTTPError as exc:
            last_err = f"HTTP {exc.code}"
            if exc.code == 404:
                return 404, b"", ""
            wait = int(exc.headers.get("Retry-After") or (3 * (attempt + 1)))
            time.sleep(min(wait, 30))
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(2.5 * (attempt + 1))
    raise RuntimeError(f"GET failed {url}: {last_err}")


DRIVER_NUMBER = 1


def fetch_session_radio(s: dict) -> dict:
    sname = s["session_name"]
    sk = s["session_key"]
    part_path = PARTS_DIR / f"{sname}_{sk}.json"
    if part_path.exists():
        try:
            return json.loads(part_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    q = urllib.parse.urlencode({"session_key": sk, "driver_number": DRIVER_NUMBER})
    st, body, _ = http_get(f"{BASE}/team_radio?{q}")
    rows = json.loads(body.decode("utf-8")) if st == 200 and body else []
    if not isinstance(rows, list):
        rows = []
    item = {
        "session_key": sk,
        "meeting_key": s["meeting_key"],
        "session_name": sname,
        "location": s["location"],
        "country_name": s.get("country_name"),
        "date_start": s["date_start"],
        "circuit_short_name": s.get("circuit_short_name"),
        "clips": [
            {
                "date": c["date"],
                "driver_number": c["driver_number"],
                "recording_url": c["recording_url"],
            }
            for c in rows
        ],
    }
    part_path.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[manifest] {sname:10s} {sk} {s['date_start'][:10]} {s['location']:<20} clips={len(rows)}", flush=True)
    return item


def main(argv: list[str] | None = None) -> None:
    global CACHE, AUDIO_DIR, PARTS_DIR, DRIVER_NUMBER
    ap = argparse.ArgumentParser(description="Fetch F1 team radio MP3s for a given season and driver from OpenF1.")
    ap.add_argument("--season", type=int, default=2025, help="F1 season year (default 2025)")
    ap.add_argument("--driver-number", type=int, default=1, help="Driver number whose radio channel to fetch (default 1 = Verstappen 2025)")
    ap.add_argument("--corpus-dir", default=".cache/gp_corpus", help="Output dir relative to repo root or absolute (gitignored)")
    ap.add_argument("--session-names", default="Race,Qualifying,Sprint,Sprint Qualifying", help="Comma-separated session_name values")
    ap.add_argument("--workers", type=int, default=4, help="Concurrent metadata API workers (default 4, keep <=4)")
    ap.add_argument("--from-date", default=None, help="Optional inclusive lower bound on session start date, YYYY-MM-DD")
    ap.add_argument("--to-date", default=None, help="Optional inclusive upper bound on session start date, YYYY-MM-DD")
    args = ap.parse_args(argv)

    DRIVER_NUMBER = args.driver_number
    CACHE = pathlib.Path(args.corpus_dir)
    if not CACHE.is_absolute():
        CACHE = ROOT / CACHE
    AUDIO_DIR = CACHE / "audio"
    PARTS_DIR = CACHE / "parts"
    for d in (AUDIO_DIR, PARTS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    session_names = [s.strip() for s in args.session_names.split(",") if s.strip()]
    sessions: list[dict] = []
    for sname in session_names:
        st, body, _ = http_get(f"{BASE}/sessions?year={args.season}&session_name={urllib.parse.quote(sname)}")
        rows = json.loads(body.decode("utf-8"))
        rows = [s for s in rows if str(s.get("date_start", "")).startswith(str(args.season))]
        if args.from_date:
            rows = [s for s in rows if str(s.get("date_start", ""))[:10] >= args.from_date]
        if args.to_date:
            rows = [s for s in rows if str(s.get("date_start", ""))[:10] <= args.to_date]
        rows.sort(key=lambda s: s["date_start"])
        print(f"[sessions] {sname}: {len(rows)}", flush=True)
        sessions.extend(rows)
    # Deduplicate by session_key in case session lists overlap
    uniq: dict[int, dict] = {}
    for s in sessions:
        uniq[int(s["session_key"])] = s
    sessions = sorted(uniq.values(), key=lambda s: (s["session_name"], s["date_start"]))

    with cf.ThreadPoolExecutor(max_workers=max(1, min(4, args.workers))) as ex:
        items = list(ex.map(fetch_session_radio, sessions))
    items.sort(key=lambda x: (x["session_name"], x["date_start"]))
    manifest = CACHE / "manifest.json"
    manifest.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    total = sum(len(i["clips"]) for i in items)
    print(f"[manifest] done: {len(items)} sessions, {total} clips", flush=True)

    # Download MP3s
    tasks: list[tuple[str, int, str, pathlib.Path]] = []
    for item in items:
        sk = item["session_key"]
        sdir = AUDIO_DIR / f"{item['session_name']}_{sk}"
        sdir.mkdir(parents=True, exist_ok=True)
        for idx, c in enumerate(sorted(item["clips"], key=lambda c: c["date"])):
            url = c["recording_url"]
            fname = url.rsplit("/", 1)[-1].split("?")[0] or f"clip_{idx:03d}.mp3"
            dest = sdir / f"{idx:03d}_{fname}"
            tasks.append((str(sk), idx, url, dest))

    def dl(t: tuple[str, int, str, pathlib.Path]) -> tuple[str, bool, int]:
        key, _idx, url, dest = t
        if dest.exists() and dest.stat().st_size > 1024:
            return key, True, dest.stat().st_size
        try:
            st, body, ctype = http_get(url, timeout=30.0, retries=4, max_bytes=MAX_MEDIA_BYTES)
            if st == 200 and len(body) > 512 and ("audio" in ctype or body[:3] == b"ID3" or body[:2] == b"\xff\xfb"):
                tmp = dest.with_suffix(".mp3.part")
                tmp.write_bytes(body)
                tmp.replace(dest)
                return key, True, len(body)
            print(f"[dl-fail] status={st} bytes={len(body)} ctype={ctype} {url[-60:]}", flush=True)
            return key, False, 0
        except Exception as exc:  # noqa: BLE001
            print(f"[dl-err] {exc} {url[-60:]}", flush=True)
            return key, False, 0

    ok = 0
    fail = 0
    nbytes = 0
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(dl, t) for t in tasks]
        for i, fut in enumerate(cf.as_completed(futs), 1):
            _k, success, sz = fut.result()
            if success:
                ok += 1
                nbytes += sz
            else:
                fail += 1
            if i % 50 == 0 or i == len(tasks):
                print(
                    f"[download] {i}/{len(tasks)} ok={ok} fail={fail} size_MB={nbytes/1e6:.1f} elapsed_s={time.time()-t0:.0f}",
                    flush=True,
                )
    print("[all-done]", flush=True)


if __name__ == "__main__":
    sys.exit(main())
