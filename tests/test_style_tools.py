from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools" / "gp_style"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_dataset import Fbank, kmeans_cosine, pitch_and_energy  # noqa: E402
from fetch_corpus import check_allowed_url, safe_url  # noqa: E402
from refine_corpus import text_unreliability  # noqa: E402


def test_safe_url_handles_non_ascii_and_keeps_escapes() -> None:
    u = "https://livetiming.formula1.com/static/2025/2025-11-09_São_Paulo_Grand_Prix/TeamRadio/x.mp3"
    fixed = safe_url(u)
    assert "S%C3%A3o_Paulo" in fixed and fixed.startswith("https://")
    already = "https://example.com/a%20b/c.mp3?x=1"
    assert safe_url(already) == already


def test_fetch_allows_only_https_openf1_and_official_media_hosts() -> None:
    import pytest

    check_allowed_url("https://api.openf1.org/v1/team_radio?session_key=1")
    check_allowed_url("https://livetiming.formula1.com/static/2025/x.mp3")
    for bad in (
        "http://api.openf1.org/v1/sessions?year=2025",
        "file:///C:/Windows/win.ini",
        "https://evil.example/x.mp3",
        "https://user:pass@api.openf1.org/v1/sessions",
        "https://api.openf1.org.evil.example/v1/sessions",
    ):
        with pytest.raises(ValueError):
            check_allowed_url(bad)


def test_fbank_and_cosine_kmeans_shapes() -> None:
    fb = Fbank(80)
    y = np.sin(np.linspace(0, 30, 16000)).astype(np.float32)
    feat = fb(y)
    assert feat.shape[0] == 1 and feat.shape[2] == 80
    rng = np.random.default_rng(0)
    a = rng.normal(size=512).astype(np.float32); a /= np.linalg.norm(a)
    b = rng.normal(size=512).astype(np.float32); b /= np.linalg.norm(b)
    while abs(float(a @ b)) > 0.2:
        b = rng.normal(size=512).astype(np.float32); b /= np.linalg.norm(b)
    X = np.stack([a + rng.normal(0, 0.01, 512) for _ in range(20)] + [b + rng.normal(0, 0.01, 512) for _ in range(20)])
    X /= np.linalg.norm(X, axis=1, keepdims=True)
    labels, centers = kmeans_cosine(X, k=2, restarts=5, seed=3)
    assert centers.shape == (2, 512) and set(labels.tolist()) == {0, 1}
    assert len(set(labels[:20].tolist())) == 1 and len(set(labels[20:].tolist())) == 1


def test_unreliability_catches_repetition_but_keeps_clean_lines() -> None:
    loop = {"text": "Pa " * 40, "avg_logprob": -0.05, "dur_s": 3.4}
    bad, reasons = text_unreliability(loop)
    assert bad and any("重复" in r for r in reasons)

    clean = {"text": "Copy, box box this lap and push on the exit.", "avg_logprob": -0.3, "dur_s": 2.8}
    bad2, reasons2 = text_unreliability(clean)
    assert not bad2 and reasons2 == []


def test_pitch_and_energy_estimates_pure_tone() -> None:
    sr = 16000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    y = (0.1 * np.sin(2 * np.pi * 126 * t)).astype(np.float32)
    st = pitch_and_energy(y, sr)
    assert st["f0_med"] is not None and abs(st["f0_med"] - 126) < 8
