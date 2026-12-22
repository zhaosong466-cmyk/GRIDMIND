from __future__ import annotations

import io
import wave
from pathlib import Path

import pytest
from PIL import Image

from pitwall import assets


def _wav_bytes(samples: bytes = b"\x00\x10" * 4800) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(samples)
    return buf.getvalue()


def test_audio_import_normalizes_to_bounded_wav(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assets, "CUSTOM_AUDIO_DIR", tmp_path)
    name = assets.save_audio_slot("radio_open", _wav_bytes())
    assert name == "radio_open.wav" and (tmp_path / name).exists()
    with wave.open(str(tmp_path / name), "rb") as w:
        assert w.getframerate() == 48000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        assert 0.09 < w.getnframes() / 48000 < 0.12
    with pytest.raises(assets.AssetError):
        assets.save_audio_slot("radio_open", b"not audio")
    with pytest.raises(assets.AssetError):
        assets.save_audio_slot("unknown", _wav_bytes())
    assert assets.custom_audio_path("radio_close") == tmp_path / "radio_close.wav"


def test_branding_import_resizes_and_rejects_bad_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assets, "CUSTOM_BRANDING_DIR", tmp_path)
    b = io.BytesIO(); Image.new("RGBA", (1600, 1200), (255, 90, 31, 180)).save(b, "PNG")
    name = assets.save_branding_slot("avatar", b.getvalue())
    assert name == "avatar.png"
    with Image.open(tmp_path / name) as im:
        assert im.mode == "RGBA" and max(im.size) <= 768
    b2 = io.BytesIO(); Image.new("RGB", (3000, 1800), (12, 14, 15)).save(b2, "PNG")
    bg = assets.save_branding_slot("background", b2.getvalue())
    assert bg == "background.jpg"
    with Image.open(tmp_path / bg) as im:
        assert im.mode == "RGB" and max(im.size) <= 2200
    with pytest.raises(assets.AssetError):
        assets.save_branding_slot("logo", b"not an image")
    with pytest.raises(assets.AssetError):
        assets.save_branding_slot("unknown", b2.getvalue())


def test_detect_image_mime_is_strict() -> None:
    b = io.BytesIO(); Image.new("RGB", (8, 8), (1, 2, 3)).save(b, "PNG")
    assert assets.detect_image_mime(b.getvalue()) == "image/png"
    with pytest.raises(assets.AssetError):
        assets.detect_image_mime(b"RIFFxxxxWEBPjunk")
