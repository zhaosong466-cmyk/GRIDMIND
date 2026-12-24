"""Fetch 2025 F1 Race + Qualifying team radio for Max Verstappen (driver #1).

Sources: OpenF1 API (metadata) and F1 official live-timing static MP3 URLs.
Raw audio and intermediate manifests stay in .cache/gp_corpus (gitignored).

Usage:
    .venv/Scripts/python.exe -u tools/gp_style/fetch_corpus.py
"""
from __future__ import annotations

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


def safe_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.quote(parts.path, safe="/%:@")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, parts.fragment))


def http_get(url: str, timeout: float = 25.0, retries: int = 5) -> tuple[int, bytes, str]:
    url = safe_url(url)
    last_err = ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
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


def fetch_session_radio(s: dict) -> dict:
    sname = s["session_name"]
    sk = s["session_key"]
    part_path = PARTS_DIR / f"{sname}_{sk}.json"
    if part_path.exists():
        try:
            return json.loads(part_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    q = urllib.parse.urlencode({"session_key": sk, "driver_number": 1})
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


def main() -> None:
    for d in (AUDIO_DIR, PARTS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    sessions: list[dict] = []
    for sname in ("Race", "Qualifying", "Sprint", "Sprint Qualifying"):
        st, body, _ = http_get(f"{BASE}/sessions?year=2025&session_name={urllib.parse.quote(sname)}")
        rows = json.loads(body.decode("utf-8"))
        rows = [s for s in rows if str(s.get("date_start", "")).startswith("2025")]
        rows.sort(key=lambda s: s["date_start"])
        print(f"[sessions] {sname}: {len(rows)}", flush=True)
        sessions.extend(rows)

    with cf.ThreadPoolExecutor(max_workers=4) as ex:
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
            st, body, ctype = http_get(url, timeout=30.0, retries=4)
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
