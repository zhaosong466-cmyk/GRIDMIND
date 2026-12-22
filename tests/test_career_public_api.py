from __future__ import annotations

from pathlib import Path

from pitwall.career import CareerStore


def _store(tmp_path: Path) -> CareerStore:
    return CareerStore(
        careers_dir=tmp_path / "careers", index_path=tmp_path / "careers" / "index.json",
        evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=tmp_path / "config.json",
    )


def test_active_driver_name_and_delete_attachment_public_methods(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.active_driver_name() is None
    drv = store.create_driver("API Driver")
    did = drv["driver_id"]
    assert store.active_id() == did and store.active_driver_name() == "API Driver"
    store.update_driver(did, {"display_name": "Renamed Driver"})
    assert store.active_driver_name() == "Renamed Driver"
    season = store.add_season(did, {"year": "2025", "label": "2025"})
    img = b"\x89PNG\r\n\x1a\n" + b"test"
    att = store.register_attachment(did, img, "a.png", "image/png", "standings", season_id=season["id"])
    assert len(store.state()["career"]["attachments"]) == 1
    assert store.delete_attachment(did, "not-found") is False
    assert len(store.state()["career"]["attachments"]) == 1
    assert store.delete_attachment(did, att["id"]) is True
    assert store.state()["career"]["attachments"] == []
    assert store.delete_attachment(did, att["id"]) is False
    # Public reload is safe/idempotent for the restored on-disk index.
    store.reload_index()
    assert store.active_driver_name() == "Renamed Driver" and store.active_id() == did


def test_delete_attachment_invalid_driver_id_is_rejected(tmp_path: Path) -> None:
    from pitwall.career import CareerError
    import pytest

    store = _store(tmp_path)
    with pytest.raises(CareerError):
        store.delete_attachment("../../escape", "x")
