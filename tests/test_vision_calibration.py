"""Real-reference-aligned schema checks for standings and R&D Progress History.

Fixtures are synthetic/anonymized (no real screenshots or personal driver data).
"""
from __future__ import annotations

import copy
from pathlib import Path

from pitwall.career import (
    CareerStore,
    DOMAIN_NOTES,
    merge_documents,
    validate_document,
)
from pitwall.vision_prompts import PERFORMANCE_PROMPT, PROMPT_DEFAULTS, RACE_RESULT_PROMPT, STANDINGS_PROMPT


CODES = ["AUS", "CHN", "JPN", "BHR", "SAU", "MIA", "MCO", "ESP", "CAN", "AUT", "AUT", "GBR",
         "BEL", "HUN", "NLD", "ITA", "AZE", "SGP", "USA", "MEX", "BRA", "VGS", "QAT", "UAE"]


def _matrix_doc(category: str, rows: list[dict], *, season: str = "Season 9") -> dict:
    prefix = "r" if category == "race" else "s"
    key = "race_standings" if category == "race" else "sprint_standings"
    cols = [{"key": "driver", "label": "车手"}, {"key": "team", "label": "车队"}]
    cols += [{"key": f"{prefix}{i + 1:02d}", "label": code} for i, code in enumerate(CODES)]
    cols.append({"key": "total_points", "label": "TOT"})
    return {
        "document_type": "standings", "title": "Standings", "period": season,
        "tables": [{"key": key, "title": f"{season} · {'正赛' if category == 'race' else '冲刺赛'}名次矩阵", "columns": cols, "rows": rows}],
        "notes": [], "confidence": 0.9, "uncertainties": [],
    }


def _row(name: str, team: str, played: list, total: int) -> dict:
    row = {"driver": name, "team": team, "total_points": total}
    for i in range(24):
        row[f"r{i + 1:02d}"] = played[i] if i < len(played) else None
    return row


def test_prompts_are_calibrated_to_real_structures_and_keep_race_result_marked_provisional() -> None:
    assert "真实参考图校准版" in STANDINGS_PROMPT and "待用实际" not in STANDINGS_PROMPT
    for token in ("R&D > STANDINGS > Standings", "race_standings", "sprint_standings", "TOT", "DNF",
                  "当前正赛 + 冲刺赛合计积分", "不是这行各格名次之和", "连续两个 AUT", "上下滚动", "未来分站", "null"):
        assert token in STANDINGS_PROMPT, token
    assert "真实参考图校准版" in PERFORMANCE_PROMPT and "待用实际" not in PERFORMANCE_PROMPT
    for token in ("Progress History", "rnd_progress_teams", "rnd_progress_axis", "生涯模式累计比赛场次编号",
                  "第一赛季第一场为 1", "129", "不是赛季积分", "没有逐点的精确数字标签", "不得把某个值移到相邻刻度", "6th", "18th"):
        assert token in PERFORMANCE_PROMPT, token
    # Unprovided per-race score sheet is still honestly provisional.
    assert "预置版 · 待用实际 F1 25 截图校准" in RACE_RESULT_PROMPT
    assert PROMPT_DEFAULTS["prompt_standings"] == STANDINGS_PROMPT
    assert PROMPT_DEFAULTS["prompt_performance"] == PERFORMANCE_PROMPT


def test_standings_race_matrix_columns_rows_dnf_blank_and_domain_note() -> None:
    played = [6, 1, 6, 2, 3, 3, 5, 1, 2, 3, 2, 12, 1, 3, 3, 2, "DNF"]
    top = validate_document(_matrix_doc("race", [
        _row("Alpha DRIVER", "Team One", played, 200),
        _row("Beta DRIVER", "Team Two", [1, 2, "DNF"], 150),
    ]), "standings")
    table = top["tables"][0]
    assert table["key"] == "race_standings" and len(table["columns"]) == 27
    assert [c["label"] for c in table["columns"]][11:13] == ["AUT", "AUT"]
    assert [c["key"] for c in table["columns"]][2:6] == ["r01", "r02", "r03", "r04"]
    assert table["rows"][0]["r17"] == "DNF" and table["rows"][0]["r18"] is None
    assert table["rows"][0]["total_points"] == 200
    assert top["notes"][0] == DOMAIN_NOTES["race_standings"]
    assert "正赛+冲刺赛合计积分" in top["notes"][0] and "不可相加" in top["notes"][0]


def test_standings_scroll_batches_merge_and_race_sprint_are_distinct_tables() -> None:
    played = [6, 1, 6, 2, 3, 3, 5, 1, 2, 3, 2, 12, 1, 3, 3, 2, "DNF"]
    top = validate_document(_matrix_doc("race", [_row("Alpha DRIVER", "Team One", played, 200), _row("Beta DRIVER", "Team Two", [1, 2, "DNF"], 150)]), "standings")
    lower = validate_document(_matrix_doc("race", [
        _row("Beta DRIVER", "Team Two", [1, 2, "DNF"], 150),  # exact overlap row
        _row("Gamma DRIVER", "Team Three", [10, None, None], 7),  # null future cell
    ]), "standings")
    race = merge_documents([top, lower])
    assert [r["driver"] for r in race["tables"][0]["rows"]] == ["Alpha DRIVER", "Beta DRIVER", "Gamma DRIVER"]
    assert race["tables"][0]["rows"][-1]["r02"] is None
    # Sprint screenshot is a different table classification; its TOT is still the combined championship total.
    sprint = validate_document(_matrix_doc("sprint", [
        {"driver": "Alpha DRIVER", "team": "Team One", "s01": 1, "s02": "DNF", "total_points": 200},
        {"driver": "Beta DRIVER", "team": "Team Two", "s01": 4, "s02": 2, "total_points": 150},
    ]), "standings")
    assert sprint["tables"][0]["key"] == "sprint_standings"
    assert "不是冲刺赛单独积分" in sprint["notes"][0] and "不可与正赛表的 TOT 重复累加" in sprint["notes"][0]
    both = merge_documents([race, sprint])
    assert [t["key"] for t in both["tables"]] == ["race_standings", "sprint_standings"]
    assert both["notes"][:2] == [DOMAIN_NOTES["race_standings"], DOMAIN_NOTES["sprint_standings"]]
    # Program must preserve displayed TOT values without summing race + sprint totals.
    by_key = {t["key"]: t for t in both["tables"]}
    assert by_key["race_standings"]["rows"][0]["total_points"] == 200
    assert by_key["sprint_standings"]["rows"][0]["total_points"] == 200
    # Re-validation is idempotent (domain notes not duplicated).
    assert validate_document(both, "standings")["notes"] == both["notes"]


def test_rnd_progress_history_schema_ticks_and_domain_notes(tmp_path: Path) -> None:
    doc = {
        "document_type": "performance", "title": "R&D · PERFORMANCE · Progress History", "period": "Season 9",
        "tables": [
            {"key": "rnd_progress_teams", "title": "R&D Performance · 车队图例与相对走势",
             "columns": [{"key": "legend_order", "label": "图例顺序"}, {"key": "team", "label": "车队"},
                         {"key": "line_color", "label": "曲线颜色"}, {"key": "trend", "label": "可见相对走势"}],
             "rows": [{"legend_order": 1, "team": "Team One", "line_color": "红色", "trend": "先平稳后明显上升并保持高位"},
                      {"legend_order": 2, "team": "Team Two", "line_color": None, "trend": None}]},
            {"key": "rnd_progress_axis", "title": "R&D Performance · 横轴刻度与底部名次",
             "columns": [{"key": "tick", "label": "生涯比赛场次"}, {"key": "bottom_result", "label": "底部名次原文"}],
             "rows": [{"tick": 129, "bottom_result": "6th"}, {"tick": 145, "bottom_result": "18th"},
                      {"tick": 146, "bottom_result": "-"}, {"tick": 147, "bottom_result": None}]},
        ],
        "notes": [], "confidence": 0.88, "uncertainties": ["部分浅色曲线对应不确定"],
    }
    validated = validate_document(doc, "performance")
    assert [t["key"] for t in validated["tables"]] == ["rnd_progress_teams", "rnd_progress_axis"]
    assert validated["tables"][1]["rows"][0] == {"tick": 129, "bottom_result": "6th"}
    assert validated["notes"][:2] == [DOMAIN_NOTES["rnd_progress_teams"], DOMAIN_NOTES["rnd_progress_axis"]]
    joined = " ".join(validated["notes"])
    assert "生涯模式累计比赛场次编号" in joined and "第一赛季第一场为 1" in joined
    assert "不是赛季积分" in joined and "不把近似像素" in joined
    # No precision ratings/ranking tables are fabricated by the calibrated shape.
    assert all(t["key"].startswith("rnd_progress_") for t in validated["tables"])


def test_career_context_exposes_calibration_notes_without_double_counting(tmp_path: Path) -> None:
    store = CareerStore(careers_dir=tmp_path / "careers", index_path=tmp_path / "careers" / "index.json",
                        evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=tmp_path / "config.json")
    drv = store.create_driver("Archive Tester")
    season = store.add_season(drv["driver_id"], {"year": "2029", "label": "Season 9"})
    played = [6, 1, 6, 2, 3, 3, 5, 1, 2, 3, 2, 12, 1, 3, 3, 2, "DNF"]
    race = _matrix_doc("race", [_row("Alpha DRIVER", "Team One", played, 200)])
    # Same combined TOT on sprint table (not a separate sprint-only score).
    sprint_raw = copy.deepcopy(_matrix_doc("sprint", [{"driver": "Alpha DRIVER", "team": "Team One", "s01": 1, "s02": None, "total_points": 200}]))
    both = merge_documents([validate_document(race, "standings"), validate_document(sprint_raw, "standings")])
    store.save_document(drv["driver_id"], season["id"], "standings", both, source="manual")
    perf = validate_document({
        "document_type": "performance", "title": "R&D · PERFORMANCE · Progress History", "period": "Season 9",
        "tables": [{"key": "rnd_progress_teams", "title": "图例", "columns": [{"key": "legend_order", "label": "图例顺序"}, {"key": "team", "label": "车队"}], "rows": [{"legend_order": 1, "team": "Team One"}]},
                   {"key": "rnd_progress_axis", "title": "刻度", "columns": [{"key": "tick", "label": "生涯比赛场次"}, {"key": "bottom_result", "label": "底部名次原文"}], "rows": [{"tick": 129, "bottom_result": "6th"}]}],
        "confidence": 0.9, "uncertainties": [],
    }, "performance")
    store.save_document(drv["driver_id"], season["id"], "performance", perf, source="manual")
    ctx = store.career_context()
    assert "积分口径：TOT 为当前正赛+冲刺赛合计积分" in ctx
    assert "TOT 仍是当前正赛+冲刺赛合计积分" in ctx and "不可与正赛表的 TOT 重复累加" in ctx
    assert "正赛名次矩阵" in ctx and "冲刺赛名次矩阵" in ctx
    assert "研发性能" in ctx and "Progress History" in ctx
    assert "生涯模式累计比赛场次编号" in ctx and "bottom_result" not in ctx
