from __future__ import annotations

import asyncio
import copy
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from pitwall.ai.context import build_messages
from pitwall.career import CareerError, CareerStore, CareerValidationError, merge_documents, validate_document, validate_tables
from pitwall.config import Config, DEFAULTS


def png_bytes(color=(180, 60, 20), size=(16, 16)) -> bytes:
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "PNG"); return b.getvalue()


STANDINGS = {
    "document_type": "standings", "title": "2025 车手与车队积分榜", "period": "第 5 站后",
    "tables": [
        {"key": "drivers_standings", "title": "车手积分榜", "columns": [{"key": "rank", "label": "名次"}, {"key": "driver", "label": "车手"}, {"key": "team", "label": "车队"}, {"key": "points", "label": "积分"}],
         "rows": [{"rank": 1, "driver": "车手甲", "team": "车队A", "points": 110}, {"rank": 2, "driver": "车手乙", "team": "车队B", "points": 98}]},
        {"key": "constructors_standings", "title": "车队积分榜", "columns": [{"key": "rank", "label": "名次"}, {"key": "team", "label": "车队"}, {"key": "points", "label": "积分"}],
         "rows": [{"rank": 1, "team": "车队A", "points": 180}, {"rank": 2, "team": "车队B", "points": 160}]},
    ],
    "notes": ["领先车队 20 分"], "confidence": 0.93, "uncertainties": [],
}


PERFORMANCE = {
    "document_type": "performance", "title": "赛车性能", "period": "2025",
    "tables": [{"key": "car_performance", "title": "综合性能", "columns": [{"key": "rank", "label": "排名"}, {"key": "team", "label": "车队"}, {"key": "rating", "label": "评价"}], "rows": [{"rank": 1, "team": "车队A", "rating": "S"}, {"rank": 2, "team": "车队B", "rating": "A"}]}],
    "notes": [], "confidence": 0.8, "uncertainties": ["页面仅显示等级"],
}


def make_store(tmp_path: Path) -> tuple[CareerStore, Path]:
    cfg_path = tmp_path / "config.json"; cfg_path.write_text(json.dumps({"profile_marker": "test"}), encoding="utf-8")
    store = CareerStore(careers_dir=tmp_path / "careers", index_path=tmp_path / "careers" / "index.json", evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=cfg_path)
    return store, cfg_path


def test_strict_document_validation_and_dedupe() -> None:
    doc = validate_document(STANDINGS, "standings")
    assert doc["tables"][0]["rows"][0]["points"] == 110
    with pytest.raises(CareerValidationError):
        validate_document({**STANDINGS, "extra": 1}, "standings")
    with pytest.raises(CareerValidationError):
        validate_document({**STANDINGS, "document_type": "performance"}, "standings")
    bad = copy.deepcopy(STANDINGS); bad["tables"][0]["rows"][0]["injected"] = "x"
    with pytest.raises(CareerValidationError):
        validate_document(bad, "standings")
    bad2 = copy.deepcopy(STANDINGS); bad2["tables"][0]["rows"][0]["points"] = {"nested": 1}
    with pytest.raises(CareerValidationError):
        validate_document(bad2, "standings")
    with pytest.raises(CareerValidationError):
        validate_tables([])
    # Merging two overlapping screenshots yields one table and unique rows.
    part2 = copy.deepcopy(STANDINGS)
    part2["confidence"] = 0.8
    part2["tables"] = [{"key": "drivers_standings", "title": "车手积分榜", "columns": [{"key": "rank", "label": "名次"}, {"key": "driver", "label": "车手"}, {"key": "team", "label": "车队"}, {"key": "points", "label": "积分"}, {"key": "wins", "label": "胜场"}],
                        "rows": [{"rank": 2, "driver": "车手乙", "team": "车队B", "points": 98}, {"rank": 3, "driver": "车手丙", "team": "车队C", "points": 77, "wins": 1}]}]
    m = merge_documents([doc, validate_document(part2, "standings")])
    assert len(m["tables"]) == 2
    drv = m["tables"][0]
    assert len([r for r in drv["rows"] if r.get("driver") == "车手乙"]) == 1
    assert len(drv["rows"]) == 3 and "wins" in [c["key"] for c in drv["columns"]]
    assert m["confidence"] == 0.8


def test_career_crud_versions_and_shared_context(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    a = store.create_driver("车手 Alpha", "Alpha Racing", "01")
    b = store.create_driver("车手 Beta")
    assert store.active_id() == b["driver_id"] and len(store.state()["profiles"]) == 2
    store.update_driver(a["driver_id"], {"team": "Alpha GP", "notes": "新秀"})
    s = store.add_season(a["driver_id"], {"year": "2025", "label": "2025 新秀赛季", "team": "Alpha GP"})
    s2 = store.add_season(a["driver_id"], {"year": "2024", "label": "2024 F2", "series": "F2", "status": "completed"})
    store.save_document(a["driver_id"], s["id"], "standings", STANDINGS, source="manual")
    store.save_document(a["driver_id"], s["id"], "performance", PERFORMANCE, source="manual")
    r = store.add_round(a["driver_id"], s["id"], {"round": "1", "name": "澳大利亚大奖赛"})
    rr = {"document_type": "race_result", "title": "正赛成绩", "period": "R1", "tables": [{"key": "race_result", "title": "正赛", "columns": [{"key": "finish_position", "label": "名次"}, {"key": "driver", "label": "车手"}], "rows": [{"finish_position": 1, "driver": "车手甲"}]}], "notes": [], "confidence": 0.9, "uncertainties": []}
    store.save_document(a["driver_id"], s["id"], "race_result", rr, round_id=r["id"], source="manual")
    # Updating standings replaces it; never appends a second copy.
    newer = copy.deepcopy(STANDINGS); newer["tables"][0]["rows"][0]["points"] = 125; newer["period"] = "第 6 站后"
    store.save_document(a["driver_id"], s["id"], "standings", newer, source="vision")
    c = store.state(a["driver_id"])["career"]
    assert len([k for k in c["seasons"][0] if k == "standings"]) == 1
    assert c["seasons"][0]["standings"]["tables"][0]["rows"][0]["points"] == 125
    assert len(c["seasons"][0]["rounds"]) == 1
    # Per-driver isolation.
    store.select_driver(a["driver_id"])
    ctx_a = store.career_context()
    assert "车手 Alpha" in ctx_a and "125" in ctx_a and "2024 F2" in ctx_a and "澳大利亚大奖赛" in ctx_a and "赛车性能" in ctx_a and "S" in ctx_a
    store.select_driver(b["driver_id"])
    ctx_b = store.career_context()
    assert "车手 Beta" in ctx_b and "车手 Alpha" not in ctx_b and "125" not in ctx_b and "暂无历史赛季" in ctx_b
    assert store.state()["active_id"] == b["driver_id"]
    # Context is injected as a system memory block for model calls.
    msgs = build_messages(system_prompt="角色", snapshot={"live": False}, gear="standard", history=[], user_text="积分榜怎样", career_context=ctx_b)
    assert any("<career_archive" in m["content"] for m in msgs if m["role"] == "system")


def test_attachments_evidence_dedupe_and_delete(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    d = store.create_driver("图库车手"); s = store.add_season(d["driver_id"], {"year": "2025"})
    img = png_bytes(); a1 = store.register_attachment(d["driver_id"], img, "a.png", "image/png", "standings", season_id=s["id"])
    a2 = store.register_attachment(d["driver_id"], img, "a-dup.png", "image/png", "standings", season_id=s["id"])
    assert a1["id"] == a2["id"] and (tmp_path / "evidence" / d["driver_id"] / a1["stored_name"]).exists()
    assert len(store.state()["career"]["attachments"]) == 1
    store.delete_driver(d["driver_id"])
    assert store.active_id() is None and not (tmp_path / "evidence" / d["driver_id"]).exists()


def test_exports_and_imports_all_scopes(tmp_path: Path) -> None:
    store, cfgp = make_store(tmp_path)
    d = store.create_driver("备份车手", "Backup Team", "7")
    s = store.add_season(d["driver_id"], {"year": "2025", "label": "2025 备份赛季"})
    store.save_document(d["driver_id"], s["id"], "standings", STANDINGS)
    r = store.add_round(d["driver_id"], s["id"], {"round": 1, "name": "测试分站"})
    store.register_attachment(d["driver_id"], png_bytes(), "s.png", "image/png", "standings", season_id=s["id"])
    store.register_attachment(d["driver_id"], png_bytes((10, 20, 30)), "r.png", "image/png", "race_result", season_id=s["id"], round_id=r["id"])
    # Season export/import duplicates season into active driver and remaps IDs.
    name, blob = store.export_bundle("season", driver_id=d["driver_id"], season_id=s["id"])
    assert name.endswith(".gmseason.zip") and len(blob) > 100
    res = store.import_bundle(blob, expected_scope="season")
    st = store.state(); assert res["ok"] and len(st["career"]["seasons"]) == 2 and len(st["career"]["attachments"]) == 4
    # Career export/import always creates a new driver even with same name.
    name, blob = store.export_bundle("career", driver_id=d["driver_id"])
    res = store.import_bundle(blob, expected_scope="career"); assert res["scope"] == "career"
    st = store.state(); assert len(st["profiles"]) == 2 and st["active_id"] == res["driver_id"] and st["career"]["profile"]["display_name"].endswith("（导入）")
    # Backup includes config marker + all drivers + assets; restore replaces existing state.
    (tmp_path / "assets" / "branding").mkdir(parents=True, exist_ok=True)
    (tmp_path / "assets" / "branding" / "logo.png").write_bytes(b"x")
    name, blob = store.export_bundle("backup"); assert name.endswith(".gmbak.zip")
    (tmp_path / "assets" / "branding" / "logo.png").unlink()
    (tmp_path / "config.json").write_text('{"changed": true}', encoding="utf-8")
    res = store.import_bundle(blob, expected_scope="backup")
    assert res["ok"] and json.loads(cfgp.read_text(encoding="utf-8"))["profile_marker"] == "test"
    assert (tmp_path / "assets" / "branding" / "logo.png").exists()
    assert len(store.state()["profiles"]) == 2
    # Bad archives are rejected without writing.
    with pytest.raises(CareerError): store.import_bundle(b"not a zip")
    with pytest.raises(CareerError): store.import_bundle(blob, expected_scope="career")


def test_markdown_boundary_docs_and_notice(tmp_path: Path) -> None:
    store, _ = make_store(tmp_path)
    d = store.create_driver("提醒车手"); store.select_driver(d["driver_id"])
    store.note_race_end("uid-1", "正赛", "正赛")
    assert store.notice and "已结束" in store.notice["title"]
    first_notice = copy.deepcopy(store.notice)
    store.note_race_end("uid-1", "正赛", "正赛"); assert store.notice == first_notice
    store.ack_notice(); assert store.notice is None
    store.select_driver(d["driver_id"]); store.note_race_end("uid-2", "冲刺赛", "冲刺赛"); assert "冲刺赛" in store.notice["title"]
    # invalid career structure rejected on import
    with pytest.raises(CareerValidationError):
        validate_document({}, "standings")
