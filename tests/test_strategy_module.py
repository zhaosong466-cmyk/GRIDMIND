"""模块 S（比赛策略 / 赛前会议）测试：校验矩阵、状态机、冲突、修订、路由与 JS 纯函数。

全部数据都建在 pytest 的 ``tmp_path`` 下，不读取也不触碰真实 ``data/strategy``。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from pitwall.strategy import (
    COMPOUNDS,
    DEFAULT_STRATEGY_DIR,
    MAX_PLANS,
    MAX_STOPS,
    MIN_PLANS,
    MIN_STOPS,
    StrategyError,
    StrategyStore,
    default_pit_laps,
    default_plans,
    register_strategy_routes,
    resize_stops,
    validate_plans,
    validate_total_laps,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
NODE = os.environ.get("GRIDMIND_NODE") or shutil.which("node") or next(
    (
        str(candidate)
        for candidate in (
            Path.home() / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "node" / "bin" / "node.exe",
            Path("C:/Program Files/nodejs/node.exe"),
        )
        if Path(candidate).is_file()
    ),
    "",
)

LIVE58 = {"session_uid": "uid-race-1", "total_laps": 58, "track_id": 10, "track_name": "上海国际赛车场"}
T0 = 1_798_720_000.0


def _store(tmp_path: Path, sink=None) -> StrategyStore:
    return StrategyStore(tmp_path / "strategy", event_sink=sink)


def _plan(letter="A", compounds=("SOFT", "MEDIUM"), pit_laps=(29,)):
    return {"id": letter, "compounds": list(compounds), "pit_laps": list(pit_laps)}


def _two_plans(total=58):
    """两个合法计划（用于验证 active_plan 保留等）。"""
    half = total // 2
    return [
        {"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [half]},
        {"id": "B", "compounds": ["MEDIUM", "HARD", "SOFT"], "pit_laps": [max(1, total // 3), max(2, (2 * total) // 3)]},
    ]


def _three_plans(total=58):
    half = total // 2
    return [
        {"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [half]},
        {"id": "B", "compounds": ["MEDIUM", "HARD"], "pit_laps": [max(1, total // 2 - 3)]},
        {"id": "C", "compounds": ["INTERMEDIATE", "WET"], "pit_laps": [max(1, total // 2 + 4)]},
    ]


def _expect_error(fn, *, status=None, code=None):
    with pytest.raises(StrategyError) as info:
        fn()
    err = info.value
    assert isinstance(err.message, str) and err.message
    assert any("\u4e00" <= ch <= "\u9fff" for ch in err.message), err.message
    if status is not None:
        assert err.status == status, (err.status, err.message)
    if code is not None:
        assert err.code == code, (err.code, err.message)
    return err


def _history_files(tmp_path: Path):
    return sorted((tmp_path / "strategy" / "history").glob("*.json"))


# =========================================================================== 校验矩阵
def test_validation_matrix_total_laps() -> None:
    assert validate_total_laps(2) == 2 and validate_total_laps(58) == 58 and validate_total_laps(999) == 999
    assert validate_total_laps(58.0) == 58 and isinstance(validate_total_laps(58.0), int)
    for bad in (0, 1, -1, -58, 1000, 100000, 1.5, 58.5, None, "58", "abc", True, False, float("nan"), float("inf"), [], {}):
        err = _expect_error(lambda bad=bad: validate_total_laps(bad), status=400, code="invalid_total_laps")
        assert "2–999" in err.message or "整数" in err.message


def test_validation_matrix_plan_counts() -> None:
    # 计划数量 0 / 1 / 4 / 5
    _expect_error(lambda: validate_plans(58, []), status=400)
    assert len(validate_plans(58, [_plan()])) == 1
    four = [
        {"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [10]},
        {"id": "B", "compounds": ["MEDIUM", "HARD"], "pit_laps": [20]},
        {"id": "C", "compounds": ["HARD", "SOFT"], "pit_laps": [30]},
        {"id": "D", "compounds": ["INTERMEDIATE", "WET"], "pit_laps": [40]},
    ]
    out = validate_plans(58, four)
    assert [p["id"] for p in out] == ["A", "B", "C", "D"]
    _expect_error(lambda: validate_plans(58, four + [_plan("E", ["SOFT", "MEDIUM"], [50])]), status=400)
    assert MIN_PLANS == 1 and MAX_PLANS == 4 and MIN_STOPS == 1 and MAX_STOPS == 4
    for not_list in (None, "plans", 5, {"id": "A"}):
        _expect_error(lambda v=not_list: validate_plans(58, v), status=400)


def test_validation_matrix_stops_and_compounds() -> None:
    # 停站 0 / 1 / 4 / 5
    _expect_error(lambda: validate_plans(58, [_plan("A", ["SOFT"], [])]), status=400)
    assert validate_plans(58, [_plan("A", ["SOFT", "MEDIUM"], [29])])[0]["pit_laps"] == [29]
    assert validate_plans(10, [_plan("A", list(COMPOUNDS), [1, 2, 3, 4])])[0]["compounds"] == list(COMPOUNDS)
    _expect_error(lambda: validate_plans(58, [_plan("A", list(COMPOUNDS) + ["SOFT"], [1, 2, 3, 4, 5])]), status=400)
    # 五种干/雨胎任选、任意混用（不附加干地两配方规则）
    for compound in COMPOUNDS:
        res = validate_plans(58, [_plan("A", [compound, "WET"], [29])])
        assert res[0]["compounds"] == [compound, "WET"]
    mixed = validate_plans(58, [_plan("A", ["wet", " intermediate ", "Soft", "hard", "MEDIUM"], [10, 20, 30, 40])])
    assert mixed[0]["compounds"] == ["WET", "INTERMEDIATE", "SOFT", "HARD", "MEDIUM"]
    for bad in ("SUPERHARD", "", "SOFT ", None, 5, "WETS"):
        if bad == "SOFT ":
            continue  # 前后空白会被规范化，属于合法输入
        _expect_error(lambda bad=bad: validate_plans(58, [_plan("A", ["SOFT", bad], [29])]), status=400)
    # 段数必须等于停站数 + 1
    _expect_error(lambda: validate_plans(58, [_plan("A", ["SOFT"], [29])]), status=400)
    _expect_error(lambda: validate_plans(58, [_plan("A", ["SOFT", "MEDIUM", "HARD"], [29])]), status=400)
    _expect_error(lambda: validate_plans(58, [{"id": "A", "compounds": "SOFT,MEDIUM", "pit_laps": [29]}]), status=400)
    # 计划 ID 必须按 A、B、C、D 连续；缺失时自动补齐；大小写规范化
    _expect_error(lambda: validate_plans(58, [_plan("B")]), status=400)
    _expect_error(lambda: validate_plans(58, [_plan("A"), _plan("C"), _plan("B")]), status=400)
    _expect_error(lambda: validate_plans(58, [_plan("A"), _plan("A")]), status=400)
    auto = validate_plans(58, [{"compounds": ["SOFT", "MEDIUM"], "pit_laps": [29]}, {"id": "", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [25]}])
    assert [p["id"] for p in auto] == ["A", "B"]
    lower = validate_plans(58, [_plan("a"), {"id": "Plan B", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [25]}])
    assert [p["id"] for p in lower] == ["A", "B"]
    _expect_error(lambda: validate_plans(58, ["not-a-plan"]), status=400)


def test_validation_matrix_boundaries_and_stints() -> None:
    def one(pits, total=58, compounds=None):
        comp = compounds or (["SOFT", "MEDIUM"] if len(pits) == 1 else ["SOFT"] * (len(pits) + 1))
        return validate_plans(total, [_plan("A", comp, pits)])

    # 合法边界：首圈即可进站、末圈前（total-1）进站、4 停全部用满
    assert one([1])[0]["pit_laps"] == [1]
    assert one([57])[0]["pit_laps"] == [57]
    assert one([1, 2, 3, 57])[0]["pit_laps"] == [1, 2, 3, 57]
    assert one([5], total=6)[0]["pit_laps"] == [5]
    assert one([1, 2, 3, 4], total=5)[0]["pit_laps"] == [1, 2, 3, 4]
    # 边界为 0、负数、等于总圈、超过总圈
    for bad in (0, -1, -50, 58, 59, 200):
        err = _expect_error(lambda bad=bad: one([bad]), status=400, code="invalid_pit_range")
        assert "计划 A" in err.message
    # 非整数：小数、字符串、布尔、None
    for bad in (2.5, "3", "29", True, False, None, [3], {"k": 3}):
        err = _expect_error(lambda bad=bad: one([bad]), status=400)
        assert "计划 A" in err.message and "整数" in err.message
    # 浮点整数值 29.0 视作整数
    assert one([29.0])[0]["pit_laps"] == [29]
    # 重复/乱序 → 0 圈 stint 被拒
    for bad in ([10, 10], [20, 10], [1, 2, 2], [30, 20, 10]):
        err = _expect_error(lambda bad=bad: one(bad), status=400, code="invalid_pit_order")
        assert "计划 A" in err.message
    # kn = total 或 > total；以及任何导致最后一段 0 圈的组合
    _expect_error(lambda: one([20, 58]), status=400, code="invalid_pit_range")
    _expect_error(lambda: one([58, 59]), status=400, code="invalid_pit_range")
    _expect_error(lambda: one([1, 2, 59], total=58), status=400)
    # 停站数超过总圈数 - 1（每个 stint ≥1 圈）
    _expect_error(lambda: validate_plans(2, [_plan("A", ["SOFT", "MEDIUM", "HARD"], [1, 2])]), status=400, code="invalid_stops")
    _expect_error(lambda: validate_plans(4, [_plan("A", list(COMPOUNDS), [1, 2, 3, 4])]), status=400, code="invalid_stops")
    assert validate_plans(2, [_plan("A", ["SOFT", "MEDIUM"], [1])])[0]["pit_laps"] == [1]
    # 原始输入不会被就地修改
    raw = _plan("A", ["soft", "medium"], [29.0])
    snapshot = json.loads(json.dumps(raw))
    validate_plans(58, [raw])
    assert raw == snapshot
    assert raw["compounds"] == ["soft", "medium"] and raw["pit_laps"] == [29.0]


def test_exported_helpers_default_generation_and_resize() -> None:
    assert default_pit_laps(58, 1) == [29]
    assert default_pit_laps(58, 2) == [20, 39]
    assert default_pit_laps(2, 1) == [1]
    assert default_pit_laps(5, 4) == [1, 2, 3, 4]
    assert default_pit_laps(999, 4)[-1] <= 998
    assert default_plans(58) == [_plan()]
    for total in (2, 3, 4, 5, 6, 10, 15, 20, 58, 70, 100, 999):
        for stops in range(1, 5):
            if stops > total - 1:
                _expect_error(lambda total=total, stops=stops: default_pit_laps(total, stops), status=400)
                continue
            pits = default_pit_laps(total, stops)
            assert len(pits) == stops and all(isinstance(k, int) for k in pits)
            assert validate_plans(total, [_plan("A", ["SOFT"] * (stops + 1), pits)])[0]["pit_laps"] == pits
            # 每段至少 1 圈且尽量均匀
            lengths = [pits[0]] + [pits[i] - pits[i - 1] for i in range(1, stops)] + [total - pits[-1]]
            assert all(n >= 1 for n in lengths) and sum(lengths) == total and max(lengths) - min(lengths) <= 1
    for bad_total in (0, 1, 1000, 1.5, "58", None, True):
        _expect_error(lambda bad_total=bad_total: default_pit_laps(bad_total, 1), status=400)
    for bad_stops in (0, 5, -1, 1.5, "2", None, True):
        _expect_error(lambda bad_stops=bad_stops: default_pit_laps(58, bad_stops), status=400)

    # resize_stops：任意 total / 目标停站数都生成合法计划
    for total in (5, 10, 20, 58, 70):
        for start_stops in range(1, 5):
            base = _plan("A", ["SOFT"] * (start_stops + 1), default_pit_laps(total, start_stops))
            for target in range(1, 5):
                resized = resize_stops(base["compounds"], base["pit_laps"], target, total)
                assert set(resized) == {"compounds", "pit_laps"}
                normalized = validate_plans(total, [_plan("A", resized["compounds"], resized["pit_laps"])])[0]
                assert len(normalized["pit_laps"]) == target and len(normalized["compounds"]) == target + 1
    # 具体语义：1→2 在最长 stint 中间插入边界，并沿用该段胎种
    r = resize_stops(["SOFT", "MEDIUM"], [29], 2, 58)
    assert r == {"compounds": ["SOFT", "SOFT", "MEDIUM"], "pit_laps": [14, 29]}
    # 2→3、3→4 继续拆分且合法
    r3 = resize_stops(r["compounds"], r["pit_laps"], 3, 58)
    assert len(r3["pit_laps"]) == 3 and validate_plans(58, [_plan("A", r3["compounds"], r3["pit_laps"])])
    r4 = resize_stops(r3["compounds"], r3["pit_laps"], 4, 58)
    assert len(r4["pit_laps"]) == 4 and validate_plans(58, [_plan("A", r4["compounds"], r4["pit_laps"])])
    # 减少停站：保留前面的边界与轮胎段
    down = resize_stops(["SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET"], [10, 20, 30, 40], 2, 58)
    assert down == {"compounds": ["SOFT", "MEDIUM", "HARD"], "pit_laps": [10, 20]}
    assert resize_stops(["WET", "WET", "WET", "WET", "WET"], [10, 20, 30, 40], 1, 58) == {"compounds": ["WET", "WET"], "pit_laps": [10]}
    # 雨胎混用保持不变量
    wet = resize_stops(["INTERMEDIATE", "WET"], [1], 3, 10)
    assert validate_plans(10, [_plan("A", wet["compounds"], wet["pit_laps"])])[0]["pit_laps"] == wet["pit_laps"]
    # 旧边界在新总圈数下不合法（修订草稿）：调整停站数会重生为合法默认
    fixed = resize_stops(["SOFT", "MEDIUM"], [50], 1, 40)
    assert fixed["pit_laps"] == [20]
    fixed2 = resize_stops(["SOFT", "MEDIUM"], [50], 3, 40)
    assert fixed2["pit_laps"] == default_pit_laps(40, 3) and validate_plans(40, [_plan("A", fixed2["compounds"], fixed2["pit_laps"])])
    # 非法目标停站数 / 输入形状
    for bad in (0, 5, -2, 1.5, "2", None, True):
        _expect_error(lambda bad=bad: resize_stops(["SOFT", "MEDIUM"], [29], bad, 58), status=400)
    _expect_error(lambda: resize_stops(["SOFT", "MEDIUM"], [29], 2, 2), status=400)
    _expect_error(lambda: resize_stops(["SOFT"], [29], 2, 58), status=400)
    _expect_error(lambda: resize_stops(["SOFT", "NOPE"], [29], 2, 58), status=400)


# =========================================================================== 草稿 / 保存
def test_fresh_store_contract_and_constants(tmp_path: Path) -> None:
    store = _store(tmp_path)
    snap = store.snapshot()
    assert COMPOUNDS == ("SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET")
    assert DEFAULT_STRATEGY_DIR == PROJECT_ROOT / "data" / "strategy"
    assert snap == {
        "schema": 1,
        "scene": {"source": "none", "session_uid": None, "track_id": None, "track_name": None,
                  "observed_total_laps": None, "manual_total_laps": None, "has_live_race": False},
        "saved": None, "draft": None, "conflict": None,
    }
    snap["scene"]["source"] = "hacked"
    snap["saved"] = {"evil": True}
    assert store.snapshot()["scene"]["source"] == "none" and store.snapshot()["saved"] is None
    # 无 live 无手动：不能保存、不能编辑
    _expect_error(lambda: store.save(), status=409, code="no_source")
    _expect_error(lambda: store.save(58, [_plan()]), status=409, code="no_source")
    _expect_error(lambda: store.update_draft(58, [_plan()]), status=409, code="no_source")
    _expect_error(lambda: store.request_revision(), status=409)
    _expect_error(lambda: store.set_active_plan("A"), status=409, code="not_saved")
    assert store.snapshot()["saved"] is None and store.snapshot()["draft"] is None
    assert not store.state_path.exists()  # 被拒绝的操作不会污染磁盘


def test_draft_persistence_never_exposed_as_saved(tmp_path: Path) -> None:
    store = _store(tmp_path)
    r = store.observe_live(LIVE58)
    assert r["saved"] is None and r["conflict"] is None
    assert r["scene"]["has_live_race"] is True and r["scene"]["source"] == "telemetry"
    assert r["scene"]["session_uid"] == "uid-race-1" and r["scene"]["observed_total_laps"] == 58
    assert r["scene"]["track_id"] == 10 and r["scene"]["track_name"] == "上海国际赛车场"
    assert r["draft"]["source"] == "telemetry" and r["draft"]["total_laps"] == 58
    assert r["draft"]["plans"] == default_plans(58) and r["draft"]["revision_of"] is None
    # 更新草稿 → 持久化；但 saved 始终为空（草稿不暴露为生效策略）
    plans = _three_plans(58)
    snap = store.update_draft(58, plans)
    assert snap["draft"]["plans"] == plans and snap["saved"] is None
    on_disk = json.loads(store.state_path.read_text(encoding="utf-8"))
    assert on_disk["saved"] is None and on_disk["draft"]["plans"] == plans
    assert "api_key" not in store.state_path.read_text(encoding="utf-8").lower()
    # 新 Store 同目录恢复草稿
    reloaded = _store(tmp_path)
    restored = reloaded.snapshot()
    assert restored["saved"] is None and restored["draft"]["plans"] == plans and restored["draft"]["total_laps"] == 58
    assert restored["draft"]["source"] == "telemetry" and restored["scene"]["has_live_race"] is False
    # 重开后同一 live 到达：保留已编辑草稿，不被默认模板覆盖
    again = reloaded.observe_live(LIVE58)
    assert again["draft"]["plans"] == plans and again["saved"] is None and again["conflict"] is None
    # 无变化再次 observe 不产生多余写盘
    before = reloaded.state_path.read_text(encoding="utf-8")
    reloaded.observe_live(LIVE58)
    assert reloaded.state_path.read_text(encoding="utf-8") == before
    assert reloaded.snapshot()["saved"] is None


def test_update_draft_rejects_invalid_and_wrong_total_without_mutating(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_live(LIVE58)
    original = _two_plans(58)
    store.update_draft(58, original)
    before_snapshot = store.snapshot()
    before_disk = store.state_path.read_text(encoding="utf-8")
    # 总圈数由实时遥测决定，不能通过草稿改
    err = _expect_error(lambda: store.update_draft(60, original), status=400, code="total_locked")
    assert "58" in err.message
    # 各种非法计划
    bad_plans = [
        [],
        _plan("A", ["SOFT", "MEDIUM"], [0]),
        _plan("A", ["SOFT", "MEDIUM"], [58]),
        _plan("A", ["SOFT", "MEDIUM"], [29, 29]),
        _plan("A", ["SOFT", "MEDIUM"], [29, 20]),
        _plan("A", ["SOFT", "NOPE"], [29]),
        _plan("A", ["SOFT"], [29]),
        _plan("B", ["SOFT", "MEDIUM"], [29]),
        [_plan("A"), _plan("A")],
        ["bad"],
        None,
        "plans",
    ]
    for bad in bad_plans:
        _expect_error(lambda bad=bad: store.update_draft(58, bad), status=400)
        assert store.snapshot() == before_snapshot
        assert store.state_path.read_text(encoding="utf-8") == before_disk
    _expect_error(lambda: store.update_draft("58", original), status=400)
    assert store.snapshot() == before_snapshot
    # 合法更新生效
    updated = _three_plans(58)
    assert store.update_draft(58, updated)["draft"]["plans"] == updated
    # 没有遗留临时文件（原子写）
    leftovers = list((tmp_path / "strategy").glob("*.tmp")) + list((tmp_path / "strategy").glob(".*.tmp"))
    assert leftovers == []


def test_save_locks_and_rejects_ordinary_edits(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_live(LIVE58)
    plans = _two_plans(58)
    store.update_draft(58, plans)
    snap = store.save()
    saved = snap["saved"]
    assert saved["strategy_id"].startswith("str_") and len(saved["strategy_id"]) > 8
    assert saved["revision"] == 1 and saved["total_laps"] == 58 and saved["source"] == "telemetry"
    assert saved["plans"] == plans and saved["active_plan"] == "A" and saved["locked"] is True
    assert isinstance(saved["saved_at"], float) and saved["saved_at"] > 0
    assert snap["draft"] is None and snap["conflict"] is None
    saved_before = json.dumps(snap["saved"], ensure_ascii=False, sort_keys=True)
    disk_before = store.state_path.read_text(encoding="utf-8")
    # 锁定后普通编辑/保存一律 409，且状态完全不变
    for call in (
        lambda: store.update_draft(58, _three_plans(58)),
        lambda: store.update_draft(58, plans),
        lambda: store.save(),
        lambda: store.save(58, plans),
        lambda: store.save(58, _three_plans(58)),
    ):
        err = _expect_error(call, status=409, code="locked")
        assert "已保存并锁定" in err.message and "不能再次编辑" in err.message
    assert json.dumps(store.snapshot()["saved"], ensure_ascii=False, sort_keys=True) == saved_before
    assert store.state_path.read_text(encoding="utf-8") == disk_before
    # 重新实例化仍为已锁定保存
    reloaded = _store(tmp_path)
    restored = reloaded.snapshot()
    assert restored["saved"] == snap["saved"] and restored["draft"] is None and restored["saved"]["locked"] is True
    # live 仍在、圈数一致：无冲突、不重发事件、不回退锁定
    events = []
    other = StrategyStore(tmp_path / "strategy", event_sink=events.append)
    after = other.observe_live(LIVE58)
    assert after["conflict"] is None and after["saved"] == snap["saved"] and events == []
    _expect_error(lambda: other.update_draft(58, plans), status=409, code="locked")


def test_save_with_explicit_arguments_and_mismatch(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_live(LIVE58)
    plans = _two_plans(58)
    # 参数非法/总圈数不匹配：失败且不留下 saved
    _expect_error(lambda: store.save(60, plans), status=400, code="total_mismatch")
    _expect_error(lambda: store.save(58, [_plan("A", ["SOFT", "MEDIUM"], [58])]), status=400)
    _expect_error(lambda: store.save(58, []), status=400)
    assert store.snapshot()["saved"] is None
    # 显式参数保存（不依赖已有 draft 内容）
    snap = store.save(58, plans)
    assert snap["saved"]["plans"] == plans and snap["saved"]["locked"] is True and snap["draft"] is None
    # 草稿存在但显式参数覆盖草稿内容
    store2 = _store(tmp_path / "other")
    store2.observe_live(LIVE58)
    store2.update_draft(58, [_plan()])
    snap2 = store2.save(58, plans)
    assert snap2["saved"]["plans"] == plans


def test_manual_mode_flow_and_validation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for bad in (0, 1, -1, 1000, 1.5, "58", None, True, False, [], {}):
        _expect_error(lambda bad=bad: store.begin_manual(bad), status=400, code="invalid_total_laps")
    assert store.snapshot()["draft"] is None and store.snapshot()["scene"]["source"] == "none"
    snap = store.begin_manual(58)
    assert snap["scene"]["source"] == "manual" and snap["scene"]["manual_total_laps"] == 58
    assert snap["scene"]["has_live_race"] is False and snap["scene"]["observed_total_laps"] is None
    assert snap["draft"]["source"] == "manual" and snap["draft"]["total_laps"] == 58 and snap["draft"]["plans"] == default_plans(58)
    assert snap["saved"] is None
    # 手动模式：可编辑；总圈数不可通过草稿偷改
    plans = _three_plans(58)
    snap = store.update_draft(58, plans)
    assert snap["draft"]["plans"] == plans and snap["draft"]["source"] == "manual"
    _expect_error(lambda: store.update_draft(59, plans), status=400, code="total_locked")
    _expect_error(lambda: store.update_draft(58, [_plan("A", ["SOFT", "MEDIUM"], [0])]), status=400)
    assert store.snapshot()["draft"]["plans"] == plans
    # 取消（再次 begin_manual 不同圈数）重新开始默认模板
    reset = store.begin_manual(70)
    assert reset["draft"]["total_laps"] == 70 and reset["draft"]["plans"] == default_plans(70) and reset["draft"]["source"] == "manual"
    assert reset["scene"]["manual_total_laps"] == 70 and reset["saved"] is None
    # 无 live 时可保存锁定 → saved.source = manual；GET/快照 source=manual
    snap = store.update_draft(70, _two_plans(70))
    snap = store.save()
    assert snap["saved"]["source"] == "manual" and snap["saved"]["total_laps"] == 70 and snap["saved"]["locked"] is True
    assert snap["scene"]["source"] == "manual" and snap["scene"]["manual_total_laps"] == 70
    assert snap["draft"] is None and snap["conflict"] is None
    saved_json = json.dumps(snap["saved"], sort_keys=True)
    # 手动保存后：普通编辑/保存/再次强制/修订全部拒绝
    _expect_error(lambda: store.update_draft(70, _plan()), status=409, code="locked")
    _expect_error(lambda: store.save(), status=409, code="locked")
    _expect_error(lambda: store.begin_manual(60), status=409, code="locked")
    _expect_error(lambda: store.request_revision(), status=409, code="revision_not_allowed")
    # 无 live 时 observe(None) 不产生冲突，不修改 saved
    snap = store.observe_live(None)
    assert snap["conflict"] is None and json.dumps(snap["saved"], sort_keys=True) == saved_json
    assert snap["scene"]["has_live_race"] is False and snap["scene"]["source"] == "manual"
    # 持久化：新 Store 恢复手动来源与 saved
    reloaded = _store(tmp_path)
    restored = reloaded.snapshot()
    assert json.dumps(restored["saved"], sort_keys=True) == saved_json
    assert restored["scene"]["source"] == "manual" and restored["scene"]["manual_total_laps"] == 70
    assert restored["draft"] is None and restored["conflict"] is None
    # 边界圈数 2 与 999 均可强制设置；total=2 默认 1 停边界 [1]
    small = store2 = _store(tmp_path / "edges")
    s2 = small.begin_manual(2)
    assert s2["draft"]["plans"] == [_plan("A", ["SOFT", "MEDIUM"], [1])]
    assert small.save()["saved"]["total_laps"] == 2 and small.snapshot()["saved"]["source"] == "manual"
    s999 = small2 = _store(tmp_path / "edges999")
    assert s999.begin_manual(999)["draft"]["total_laps"] == 999
    assert s999.begin_manual(999)["draft"]["plans"][0]["pit_laps"] == [500]


def test_begin_manual_rejected_when_live_race_active(tmp_path: Path) -> None:
    store = _store(tmp_path)
    snap = store.observe_live(LIVE58)
    before = json.dumps(snap, sort_keys=True)
    err = _expect_error(lambda: store.begin_manual(60), status=409, code="live_active")
    assert "实时正赛遥测" in err.message
    assert json.dumps(store.snapshot(), sort_keys=True) == before
    # live 消失后回到遮罩；此时可以强制设置
    store.observe_live(None)
    snap = store.begin_manual(60)
    assert snap["scene"]["source"] == "manual" and snap["draft"]["total_laps"] == 60 and snap["saved"] is None


# =========================================================================== 冲突
def test_conflict_manual_saved_then_live_mismatch_and_recovery(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.begin_manual(58)
    plans = _two_plans(58)
    store.update_draft(58, plans)
    saved = store.save()["saved"]
    saved_before = json.dumps(saved, sort_keys=True, ensure_ascii=False)
    # 手动保存但尚无 live：不冲突；等 live 到达再比较/绑定
    snap = store.observe_live(None)
    assert snap["conflict"] is None and events == [] and snap["scene"]["session_uid"] is None
    # 实时遥测值恰好等于手动值：绑定该场次，无冲突、保持锁定
    snap = store.observe_live(LIVE58, now=T0)
    assert snap["conflict"] is None and events == []
    assert snap["scene"]["session_uid"] == "uid-race-1" and snap["scene"]["has_live_race"] is True
    assert snap["scene"]["source"] == "telemetry" and json.dumps(snap["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    assert snap["saved"]["locked"] is True and snap["saved"]["source"] == "manual"
    # 同一已绑定场次遥测读数为 60：冲突出现，saved 完全不变
    live60 = {"session_uid": "uid-race-1", "total_laps": 60, "track_id": 10, "track_name": "上海国际赛车场"}
    snap = store.observe_live(live60, now=T0 + 10)
    conflict = snap["conflict"]
    assert conflict is not None and set(conflict) == {"id", "saved_total_laps", "live_total_laps", "live_session_uid", "detected_at", "notified"}
    assert conflict["id"].startswith("cf_") and conflict["saved_total_laps"] == 58 and conflict["live_total_laps"] == 60
    assert conflict["live_session_uid"] == "uid-race-1" and conflict["detected_at"] == T0 + 10 and conflict["notified"] is True
    assert json.dumps(snap["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    assert snap["saved"]["plans"] == plans and snap["saved"]["total_laps"] == 58 and snap["saved"]["locked"] is True
    assert snap["draft"] is None
    # event_sink：新冲突只出现一次
    assert len(events) == 1
    ev = events[0]
    assert ev["type"] == "conflict_started" and ev["conflict_started"] is True and ev["conflict"] == conflict
    # 反复 observe（包括改变 now/赛道信息）不重复事件、不修改 saved
    for _ in range(5):
        snap2 = store.observe_live(live60, now=T0 + 20)
        assert snap2["conflict"]["id"] == conflict["id"] and len(events) == 1
        assert json.dumps(snap2["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    # 主 AI 独立实例（持久化 notified）首次 observe 也不再重复派发
    events2: list[dict] = []
    other = StrategyStore(tmp_path / "strategy", event_sink=events2.append)
    reloaded = other.observe_live(live60)
    assert events2 == [] and reloaded["conflict"]["id"] == conflict["id"]
    assert json.dumps(reloaded["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    # 冲突期间普通编辑/保存仍被锁定拒绝
    _expect_error(lambda: store.update_draft(60, _two_plans(60)), status=409, code="locked")
    _expect_error(lambda: store.save(), status=409, code="locked")
    _expect_error(lambda: store.save(60, _two_plans(60)), status=409, code="locked")
    # 实时圈数继续变化（60→62）：仍是同一次冲突（同一 id），只更新实时读数，不重发事件
    snap = store.observe_live({"session_uid": "uid-race-1", "total_laps": 62}, now=T0 + 30)
    assert snap["conflict"]["id"] == conflict["id"] and snap["conflict"]["live_total_laps"] == 62
    assert len(events) == 1
    # 遥测值恢复一致：冲突清除，saved 不变
    snap = store.observe_live(LIVE58, now=T0 + 40)
    assert snap["conflict"] is None and len(events) == 1
    assert json.dumps(snap["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    # 再次不一致：新的冲突（新 id）+ 新的一次事件
    snap = store.observe_live(live60, now=T0 + 50)
    assert snap["conflict"]["id"] != conflict["id"] and snap["conflict"]["live_total_laps"] == 60
    assert len(events) == 2 and events[1]["conflict"]["id"] == snap["conflict"]["id"]
    assert json.dumps(snap["saved"], sort_keys=True, ensure_ascii=False) == saved_before
    # 持久化新冲突后再次恢复也不重发
    events3: list[dict] = []
    third = StrategyStore(tmp_path / "strategy", event_sink=events3.append)
    assert third.observe_live(live60)["conflict"]["id"] == snap["conflict"]["id"] and events3 == []


def test_conflict_detected_on_first_live_for_unbound_manual_save(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.begin_manual(58)
    saved = store.save()["saved"]
    saved_before = json.dumps(saved, sort_keys=True)
    live60 = {"session_uid": "uid-new", "total_laps": 60}
    snap = store.observe_live(live60, now=T0)
    assert snap["conflict"] is not None and snap["conflict"]["saved_total_laps"] == 58 and snap["conflict"]["live_total_laps"] == 60
    assert snap["conflict"]["live_session_uid"] == "uid-new" and snap["scene"]["session_uid"] == "uid-new"
    assert json.dumps(snap["saved"], sort_keys=True) == saved_before and snap["saved"]["locked"] is True
    assert len(events) == 1 and events[0]["type"] == "conflict_started"
    # 对手动保存的同一场次，遥测回落到一致 → 清冲突
    snap = store.observe_live({"session_uid": "uid-new", "total_laps": 58})
    assert snap["conflict"] is None and len(events) == 1 and json.dumps(snap["saved"], sort_keys=True) == saved_before


def test_conflict_for_telemetry_saved_when_live_total_changes(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.observe_live(LIVE58)
    plans = _two_plans(58)
    store.update_draft(58, plans)
    saved = store.save()["saved"]
    assert saved["source"] == "telemetry"
    saved_before = json.dumps(saved, sort_keys=True)
    assert store.observe_live(LIVE58)["conflict"] is None and events == []
    snap = store.observe_live({"session_uid": "uid-race-1", "total_laps": 59}, now=T0 + 5)
    conflict = snap["conflict"]
    assert conflict is not None and conflict["saved_total_laps"] == 58 and conflict["live_total_laps"] == 59
    assert len(events) == 1 and events[0]["conflict"] == conflict
    assert json.dumps(snap["saved"], sort_keys=True) == saved_before and snap["saved"]["locked"] is True
    # 重复 GET/observe 不重复
    for _ in range(3):
        assert store.observe_live({"session_uid": "uid-race-1", "total_laps": 59})["conflict"]["id"] == conflict["id"]
        assert len(events) == 1
    # 恢复一致 → 清冲突不改 saved
    snap = store.observe_live(LIVE58)
    assert snap["conflict"] is None and len(events) == 1 and json.dumps(snap["saved"], sort_keys=True) == saved_before


def test_event_sink_failure_is_isolated(tmp_path: Path) -> None:
    calls: list[dict] = []

    def bad_sink(event):
        calls.append(event)
        raise RuntimeError("TTS 队列不可用")

    store = _store(tmp_path, bad_sink)
    store.begin_manual(58)
    store.save()
    snap = store.observe_live({"session_uid": "u", "total_laps": 60})  # 不得抛出
    assert snap["conflict"] is not None and snap["conflict"]["notified"] is True
    assert len(calls) == 1
    store.observe_live({"session_uid": "u", "total_laps": 60})
    store.observe_live({"session_uid": "u", "total_laps": 61})
    assert len(calls) == 1


# =========================================================================== 修订
def _conflict_store(tmp_path: Path, sink=None, *, plans=None, active="A", total_saved=58, live_total=60):
    store = _store(tmp_path, sink)
    store.begin_manual(total_saved)
    chosen = plans or _two_plans(total_saved)
    store.update_draft(total_saved, chosen)
    saved = store.save()["saved"]
    if active != "A":
        saved = store.set_active_plan(active)["saved"]
    live = {"session_uid": "uid-conflict", "total_laps": live_total, "track_id": 10, "track_name": "上海国际赛车场"}
    snap = store.observe_live(live, now=T0)
    assert snap["conflict"] is not None and snap["saved"]["active_plan"] == active
    return store, live, saved


def test_revision_requires_conflict(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _expect_error(lambda: store.request_revision(), status=409, code="revision_not_allowed")
    store.observe_live(LIVE58)
    _expect_error(lambda: store.request_revision(), status=409, code="revision_not_allowed")
    store.update_draft(58, _two_plans(58))
    store.save()
    _expect_error(lambda: store.request_revision(), status=409, code="revision_not_allowed")
    # 冲突出现后取消修订（未开始也可幂等取消）仍允许再次请求
    store.observe_live({"session_uid": "uid-race-1", "total_laps": 60})
    assert store.snapshot()["conflict"] is not None
    store.cancel_revision()
    _expect_error(lambda: store.update_draft(60, _two_plans(60)), status=409, code="locked")
    _expect_error(lambda: store.save(), status=409, code="locked")


def test_revision_draft_save_invalid_then_valid(tmp_path: Path) -> None:
    events: list[dict] = []
    store, live60, saved = _conflict_store(tmp_path, events.append, active="B")
    conflict_before = json.dumps(store.snapshot()["conflict"], sort_keys=True)
    saved_before = json.dumps(saved, sort_keys=True)
    # 请求修订：旧 saved 仍锁定生效，草稿为旧策略副本，总圈数为实时值
    snap = store.request_revision()
    draft = snap["draft"]
    assert draft["source"] == "revision" and draft["total_laps"] == 60
    assert draft["revision_of"] == saved["strategy_id"] and draft["plans"] == saved["plans"]
    assert snap["saved"] == saved and snap["saved"]["locked"] is True and json.dumps(snap["saved"], sort_keys=True) == saved_before
    assert json.dumps(snap["conflict"], sort_keys=True) == conflict_before and len(events) == 1
    # 重复 request_revision 幂等，保留已编辑内容
    edited = _three_plans(60)
    store.update_draft(60, edited)
    assert store.request_revision()["draft"]["plans"] == edited
    # 修订草稿 total 不能改，必须是实时值
    err = _expect_error(lambda: store.update_draft(58, edited), status=400, code="total_locked")
    assert "60" in err.message
    # 修订允许结构合法但边界非法的草稿（旧边界可能超出新总圈数）
    illegal = [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [60]}, {"id": "B", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [20]}]
    snap = store.update_draft(60, illegal)
    assert snap["draft"]["plans"] == illegal and len(events) == 1
    err = _expect_error(lambda: store.save(), status=400)
    assert "计划 A" in err.message and "60" in err.message
    snap = store.snapshot()
    assert snap["saved"] == saved and json.dumps(snap["conflict"], sort_keys=True) == conflict_before
    assert snap["draft"]["plans"] == illegal  # 失败后草稿仍在，供玩家修正
    assert _history_files(tmp_path) == []  # 未成功保存前不留档/不替换旧策略
    # 结构性错误（轮胎段数不符）直接拒绝
    _expect_error(lambda: store.update_draft(60, [{"id": "A", "compounds": ["SOFT"], "pit_laps": [20, 30]}]), status=400)
    assert store.snapshot()["draft"]["plans"] == illegal
    # 玩家修正 → 合法保存：revision+1，同 strategy_id，total 生效，active B 保留，冲突清除
    fixed = _three_plans(60)
    fixed[1] = {"id": "B", "compounds": ["SOFT", "MEDIUM", "HARD"], "pit_laps": [15, 35]}
    store.update_draft(60, fixed)
    snap = store.save()
    new_saved = snap["saved"]
    assert new_saved["strategy_id"] == saved["strategy_id"] and new_saved["revision"] == 2
    assert new_saved["total_laps"] == 60 and new_saved["source"] == "telemetry" and new_saved["locked"] is True
    assert new_saved["plans"] == fixed and new_saved["active_plan"] == "B"
    assert new_saved["saved_at"] >= saved["saved_at"]
    assert snap["conflict"] is None and snap["draft"] is None and snap["scene"]["source"] == "telemetry"
    assert snap["scene"]["has_live_race"] is True and snap["scene"]["session_uid"] == "uid-conflict"
    assert len(events) == 1  # 修订不重复派发冲突事件
    # 旧修订已留档 history/
    files = _history_files(tmp_path)
    assert len(files) == 1 and files[0].name.startswith("revision_")
    archived = json.loads(files[0].read_text(encoding="utf-8"))
    assert archived["kind"] == "gridmind.strategy.archive" and archived["reason"] == "revision"
    assert archived["state"]["saved"]["revision"] == 1 and archived["state"]["saved"]["total_laps"] == 58
    assert archived["state"]["saved"]["plans"] == saved["plans"] and archived["state"]["conflict"] is not None
    # 新 saved 仍锁定；再编辑/保存被拒绝；新 live 同值不再冲突
    _expect_error(lambda: store.update_draft(60, fixed), status=409, code="locked")
    _expect_error(lambda: store.save(), status=409, code="locked")
    assert store.observe_live(live60)["conflict"] is None and len(events) == 1
    # 持久化：重启后仍为 revision 2
    restored = _store(tmp_path).snapshot()
    assert restored["saved"]["revision"] == 2 and restored["saved"]["plans"] == fixed and restored["conflict"] is None
    assert restored["draft"] is None


def test_revision_active_plan_falls_back_to_a_when_removed(tmp_path: Path) -> None:
    store, live60, saved = _conflict_store(tmp_path, active="B")
    store.request_revision()
    only_a = _two_plans(60)
    snap = store.save(60, only_a)
    assert [p["id"] for p in snap["saved"]["plans"]] == ["A", "B"]  # _two_plans 60 产生 A/B 两个计划
    # 用只有一个计划的新修订场景：先直接构造另一场冲突
    (tmp_path / "second").mkdir()
    store2, _, saved2 = _conflict_store(tmp_path / "second", active="B")
    store2.request_revision()
    snap2 = store2.save(60, only_a[:1])
    assert snap2["saved"]["active_plan"] == "A" and snap2["saved"]["revision"] == 2
    assert [p["id"] for p in snap2["saved"]["plans"]] == ["A"]
    assert saved["active_plan"] == "B" and saved2["active_plan"] == "B"


def test_revision_from_telemetry_shrink_keeps_invalid_old_bounds_until_fixed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    live58 = {"session_uid": "uid-shrink", "total_laps": 58}
    store.observe_live(live58)
    late_pit = [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [50]}]
    store.update_draft(58, late_pit)
    saved = store.save()["saved"]
    # 同场实时圈数骤降到 40：冲突；saved 仍为 58 圈 [50]
    snap = store.observe_live({"session_uid": "uid-shrink", "total_laps": 40}, now=T0 + 100)
    assert snap["conflict"] is not None and snap["conflict"]["saved_total_laps"] == 58 and snap["conflict"]["live_total_laps"] == 40
    assert snap["saved"]["plans"] == late_pit
    snap = store.request_revision()
    assert snap["draft"]["total_laps"] == 40 and snap["draft"]["plans"] == late_pit  # 旧边界 50 超出 40 圈，保留为非法
    err = _expect_error(lambda: store.save(), status=400)
    assert "计划 A" in err.message and "1–39" in err.message  # 指明具体计划、非法边界与可用范围
    assert store.snapshot()["saved"]["total_laps"] == 58
    # 实时又变化到 42：修订草稿约束跟随，但已编辑计划保留
    store.observe_live({"session_uid": "uid-shrink", "total_laps": 42}, now=T0 + 110)
    assert store.snapshot()["draft"]["total_laps"] == 42 and store.snapshot()["draft"]["plans"] == late_pit
    store.update_draft(42, [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [20]}])
    snap = store.save()
    assert snap["saved"]["revision"] == 2 and snap["saved"]["total_laps"] == 42
    assert snap["saved"]["plans"] == [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [20]}]
    assert snap["saved"]["active_plan"] == "A" and snap["conflict"] is None
    files = _history_files(tmp_path)
    assert len(files) == 1 and json.loads(files[0].read_text(encoding="utf-8"))["state"]["saved"]["total_laps"] == 58
    # 若实时回到 58 一致：冲突自动清除 + 修订草稿丢弃，saved 不变
    store2 = _store(tmp_path / "recover")
    store2.observe_live(live58)
    store2.update_draft(58, late_pit)
    store2.save()
    store2.observe_live({"session_uid": "uid-shrink", "total_laps": 40})
    store2.request_revision()
    snap = store2.observe_live(live58)
    assert snap["conflict"] is None and snap["draft"] is None and snap["saved"]["revision"] == 1
    _expect_error(lambda: store2.save(), status=409, code="locked")
    _expect_error(lambda: store2.update_draft(58, late_pit), status=409, code="locked")


def test_revision_cancel_keeps_old_policy_and_conflict(tmp_path: Path) -> None:
    events: list[dict] = []
    store, live60, saved = _conflict_store(tmp_path, events.append)
    saved_json = json.dumps(saved, sort_keys=True)
    store.request_revision()
    store.update_draft(60, _three_plans(60))
    snap = store.cancel_revision()
    assert snap["draft"] is None
    assert json.dumps(snap["saved"], sort_keys=True) == saved_json and snap["saved"]["locked"] is True and snap["saved"]["revision"] == 1
    assert snap["conflict"] is not None and snap["conflict"]["saved_total_laps"] == 58 and snap["conflict"]["live_total_laps"] == 60
    assert len(events) == 1
    # 取消后普通编辑/保存被拒；再次请求修订从旧 saved 重新复制（之前编辑不残留）
    _expect_error(lambda: store.update_draft(60, _three_plans(60)), status=409, code="locked")
    _expect_error(lambda: store.save(), status=409, code="locked")
    again = store.request_revision()
    assert again["draft"]["plans"] == saved["plans"] and again["draft"]["total_laps"] == 60 and len(events) == 1
    # 取消幂等；保持原策略不重复 TTS
    assert store.cancel_revision()["draft"] is None
    repeated = store.observe_live(live60)
    assert repeated["saved"] == saved and repeated["conflict"] is not None and len(events) == 1
    # 玩家最终不修订：旧策略继续生效，可继续切换激活计划
    assert store.set_active_plan("B")["saved"]["active_plan"] == "B"
    # 持久化：取消状态重启后依然保留冲突与原 saved
    restored = _store(tmp_path).snapshot()
    assert restored["draft"] is None and restored["conflict"] is not None and restored["saved"]["revision"] == 1


def test_revision_save_blocked_when_live_interrupted(tmp_path: Path) -> None:
    events: list[dict] = []
    store, live60, saved = _conflict_store(tmp_path, events.append)
    store.request_revision()
    snap = store.observe_live(None)
    assert snap["conflict"] is not None and snap["conflict"]["live_total_laps"] == 60  # 冲突保持，不重发
    assert snap["draft"]["source"] == "revision" and len(events) == 1
    err = _expect_error(lambda: store.save(60, _two_plans(60)), status=409, code="live_unavailable")
    assert "遥测" in err.message
    assert store.snapshot()["saved"] == saved and store.snapshot()["conflict"] is not None
    assert _history_files(tmp_path) == []
    # live 恢复：仍处冲突，修订草稿可保存
    snap = store.observe_live(live60)
    assert snap["conflict"] is not None and snap["draft"]["source"] == "revision"
    snap = store.save()
    assert snap["saved"]["revision"] == 2 and snap["conflict"] is None and len(events) == 1


# =========================================================================== 新场次
def test_new_session_uid_archives_old_state_and_does_not_pollute(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.begin_manual(58)
    old_plans = _two_plans(58)
    store.update_draft(58, old_plans)
    old_saved = store.save()["saved"]
    snap = store.observe_live({"session_uid": "uid-one", "total_laps": 60}, now=T0)
    assert snap["conflict"] is not None and len(events) == 1
    old_conflict_id = snap["conflict"]["id"]
    # 新场：新 UID，实测 70 圈
    snap = store.observe_live({"session_uid": "uid-two", "total_laps": 70, "track_id": 30, "track_name": "拉斯维加斯"}, now=T0 + 3600)
    assert snap["saved"] is None and snap["conflict"] is None
    assert snap["scene"]["session_uid"] == "uid-two" and snap["scene"]["observed_total_laps"] == 70
    assert snap["scene"]["source"] == "telemetry" and snap["scene"]["has_live_race"] is True
    assert snap["scene"]["track_id"] == 30 and snap["scene"]["track_name"] == "拉斯维加斯"
    assert snap["scene"]["manual_total_laps"] is None
    assert snap["draft"]["source"] == "telemetry" and snap["draft"]["total_laps"] == 70
    assert snap["draft"]["plans"] == default_plans(70) and snap["draft"]["revision_of"] is None
    assert len(events) == 1  # 新场不承诺旧 TTS，也不产生新冲突
    # 旧场状态留档 history/（含旧 saved 与旧 conflict），不用于新场
    files = _history_files(tmp_path)
    assert len(files) == 1 and files[0].name.startswith("new_session_")
    archived = json.loads(files[0].read_text(encoding="utf-8"))
    assert archived["reason"] == "new_session" and archived["archived_at"] == T0 + 3600
    assert archived["state"]["saved"]["strategy_id"] == old_saved["strategy_id"]
    assert archived["state"]["conflict"]["id"] == old_conflict_id and archived["state"]["scene"]["session_uid"] == "uid-one"
    # 新场草稿可正常编辑/保存，与旧策略完全无关
    new_plans = _two_plans(70)
    store.update_draft(70, new_plans)
    new_snap = store.save()
    assert new_snap["saved"]["strategy_id"] != old_saved["strategy_id"]
    assert new_snap["saved"]["revision"] == 1 and new_snap["saved"]["total_laps"] == 70
    assert new_snap["saved"]["source"] == "telemetry" and new_snap["saved"]["plans"] == new_plans
    # 旧 UID 的圈数不会影响新场
    assert store.observe_live({"session_uid": "uid-two", "total_laps": 70})["conflict"] is None
    assert len(events) == 1


def test_bound_telemetry_saved_not_used_for_new_session(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.observe_live(LIVE58)
    old_plans = _two_plans(58)
    store.update_draft(58, old_plans)
    old_saved = store.save()["saved"]
    # 新 UID 实测 62：旧 saved 留档，新场未锁定、无冲突
    snap = store.observe_live({"session_uid": "uid-race-2", "total_laps": 62}, now=T0 + 7200)
    assert snap["saved"] is None and snap["conflict"] is None and events == []
    assert snap["draft"]["source"] == "telemetry" and snap["draft"]["total_laps"] == 62
    assert snap["scene"]["session_uid"] == "uid-race-2" and snap["scene"]["observed_total_laps"] == 62
    files = _history_files(tmp_path)
    assert len(files) == 1 and json.loads(files[0].read_text(encoding="utf-8"))["state"]["saved"] == old_saved
    # 新场未锁定时普通编辑不再被旧 saved 阻塞
    plans = _three_plans(62)
    assert store.update_draft(62, plans)["draft"]["plans"] == plans
    # 重启恢复后，旧场 saved 不会被误用；仍是新场草稿
    restored = _store(tmp_path).snapshot()
    assert restored["saved"] is None and restored["draft"]["total_laps"] == 62 and restored["draft"]["plans"] == plans
    assert restored["scene"]["session_uid"] == "uid-race-2"


def test_unsaved_manual_draft_is_replaced_by_real_telemetry(tmp_path: Path) -> None:
    events: list[dict] = []
    store = _store(tmp_path, events.append)
    store.begin_manual(58)
    manual_plans = _two_plans(58)
    store.update_draft(58, manual_plans)
    # 尚未保存，真实遥测到达：以实测总圈数生成遥测草稿（未保存的手动草稿不生效）
    snap = store.observe_live({"session_uid": "uid-real", "total_laps": 60}, now=T0)
    assert snap["saved"] is None and snap["conflict"] is None and events == []
    assert snap["scene"]["source"] == "telemetry" and snap["scene"]["has_live_race"] is True
    assert snap["scene"]["manual_total_laps"] is None and snap["scene"]["session_uid"] == "uid-real"
    assert snap["draft"]["source"] == "telemetry" and snap["draft"]["total_laps"] == 60
    assert snap["draft"]["plans"] == default_plans(60)
    assert len(_history_files(tmp_path)) == 0


def test_telemetry_draft_tracks_live_total_changes_and_stays_valid(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_live({"session_uid": "uid-t", "total_laps": 58})
    # 在 58 圈下编辑出 4 停计划
    four = [{"id": "A", "compounds": list(COMPOUNDS), "pit_laps": [10, 20, 30, 40]}]
    store.update_draft(58, four)
    # 同场实测变为 4 圈：草稿总圈数跟随，4 停无法成立，自动收缩为合法 3 停
    snap = store.observe_live({"session_uid": "uid-t", "total_laps": 4})
    assert snap["draft"]["total_laps"] == 4 and snap["saved"] is None and snap["conflict"] is None
    checked = validate_plans(4, snap["draft"]["plans"])
    assert checked[0]["pit_laps"] == [1, 2, 3]
    # 实时值增大但旧边界合法：保留玩家编辑
    store.observe_live({"session_uid": "uid-t", "total_laps": 10})
    store.update_draft(10, [{"id": "A", "compounds": ["SOFT", "HARD"], "pit_laps": [4]}])
    snap = store.observe_live({"session_uid": "uid-t", "total_laps": 20})
    assert snap["draft"]["total_laps"] == 20 and snap["draft"]["plans"][0]["pit_laps"] == [4]
    assert snap["draft"]["plans"][0]["compounds"] == ["SOFT", "HARD"]
    # live 消失不会删除未保存草稿
    snap = store.observe_live(None)
    assert snap["scene"]["has_live_race"] is False and snap["draft"]["total_laps"] == 20
    _expect_error(lambda: store.update_draft(20, snap["draft"]["plans"]), status=409, code="no_source")
    # 回到该场次并观察 live：草稿保留
    snap = store.observe_live({"session_uid": "uid-t", "total_laps": 20})
    assert snap["draft"]["plans"][0]["pit_laps"] == [4] and snap["scene"]["has_live_race"] is True


def test_invalid_live_payload_is_treated_as_absent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_live(LIVE58)
    for bad in (None, {}, {"session_uid": "u"}, {"total_laps": 58}, {"session_uid": "u", "total_laps": 1},
                {"session_uid": "u", "total_laps": 1000}, {"session_uid": "u", "total_laps": 0}, {"session_uid": "", "total_laps": 58}, "live", []):
        snap = store.observe_live(bad)  # type: ignore[arg-type]
        assert snap["scene"]["has_live_race"] is False and snap["saved"] is None and snap["conflict"] is None
    # 有效 live 作为字符串整数给出也接受（远程/配置来源的宽容转换）
    snap = store.observe_live({"session_uid": "uid-str", "total_laps": "58"})
    assert snap["scene"]["has_live_race"] is True and snap["scene"]["observed_total_laps"] == 58
    assert store.observe_live({"session_uid": "uid-str", "total_laps": 58})["scene"]["has_live_race"] is True


# =========================================================================== set_active_plan
def test_set_active_plan_semantics(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _expect_error(lambda: store.set_active_plan("A"), status=409, code="not_saved")
    store.observe_live(LIVE58)
    _expect_error(lambda: store.set_active_plan("A"), status=409, code="not_saved")  # 草稿未保存不算
    plans = _three_plans(58)
    store.update_draft(58, plans)
    snap = store.save()
    saved = snap["saved"]
    saved_plans_before = json.dumps(saved["plans"], sort_keys=True)
    result = store.set_active_plan("b")
    assert result["saved"]["active_plan"] == "B"
    assert json.dumps(result["saved"]["plans"], sort_keys=True) == saved_plans_before
    assert result["saved"]["total_laps"] == saved["total_laps"] and result["saved"]["revision"] == 1
    assert result["saved"]["strategy_id"] == saved["strategy_id"] and result["saved"]["locked"] is True
    # 大小写/Plan 前缀规范化
    assert store.set_active_plan(" C ")["saved"]["active_plan"] == "C"
    assert store.set_active_plan("Plan B")["saved"]["active_plan"] == "B"
    assert store.set_active_plan("B")["saved"]["active_plan"] == "B"
    # 非法：不存在 / 非字符串 / 空 / 越界 → StrategyError，原值不变
    for bad in ("D", "X", "", "   ", None, 1, ["B"], {"plan": "B"}, "../B", "AB"):
        err = _expect_error(lambda bad=bad: store.set_active_plan(bad))  # type: ignore[arg-type]
        assert isinstance(err.message, str) and "B" in store.snapshot()["saved"]["active_plan"]
    assert store.snapshot()["saved"]["active_plan"] == "B"
    # 返回副本：修改不影响 store
    result["saved"]["active_plan"] = "D"
    result["saved"]["plans"].clear()
    assert store.snapshot()["saved"]["active_plan"] == "B" and len(store.snapshot()["saved"]["plans"]) == 3
    # 持久化
    re = _store(tmp_path)
    assert re.snapshot()["saved"]["active_plan"] == "B"
    # 只有 A 时切 B 失败，A 保持不变
    store2 = _store(tmp_path / "one")
    store2.observe_live(LIVE58)
    store2.update_draft(58, [_plan()])
    store2.save()
    _expect_error(lambda: store2.set_active_plan("B"), status=400, code="unknown_plan")
    assert store2.snapshot()["saved"]["active_plan"] == "A"
    # 冲突期间仍可切换原 saved 的激活计划，不影响 conflict/saved 其他字段
    store3 = _store(tmp_path / "conf")
    store3.begin_manual(58)
    store3.update_draft(58, _two_plans(58))
    store3.save()
    store3.observe_live({"session_uid": "uid-x", "total_laps": 60})
    conflict_before = json.dumps(store3.snapshot()["conflict"], sort_keys=True)
    snap3 = store3.set_active_plan("B")
    assert snap3["saved"]["active_plan"] == "B" and json.dumps(snap3["conflict"], sort_keys=True) == conflict_before
    assert snap3["saved"]["total_laps"] == 58


# =========================================================================== 损坏 / 原子 / 路由
def test_corrupt_state_file_degrades_safely(tmp_path: Path) -> None:
    root = tmp_path / "strategy"
    root.mkdir()
    (root / "state.json").write_text("{ this is not json", encoding="utf-8")
    store = StrategyStore(root)
    assert store.snapshot()["saved"] is None and store.snapshot()["draft"] is None and store.snapshot()["scene"]["source"] == "none"
    quarantined = list(root.glob("state.json.corrupt-*"))
    assert len(quarantined) == 1 and quarantined[0].read_text(encoding="utf-8") == "{ this is not json"
    # 降级后仍可正常工作
    snap = store.observe_live(LIVE58)
    assert snap["draft"]["total_laps"] == 58 and snap["saved"] is None
    # 合法 JSON 但顶层不是状态对象
    for bad in ("[1, 2, 3]", json.dumps({"schema": 1, "scene": "oops", "saved": {"bad": True}, "draft": 5, "conflict": "x"}),
                json.dumps({"schema": 99})):
        (root / "state.json").write_text(bad, encoding="utf-8")
        reloaded = StrategyStore(root)
        snap = reloaded.snapshot()
        assert snap["saved"] is None and snap["draft"] is None and snap["conflict"] is None
        assert snap["scene"]["has_live_race"] is False
    # 合法外层但 saved 内部损坏：丢弃损坏 saved 而不是让应用无法启动
    broken_saved = {"schema": 1, "scene": {"source": "telemetry", "session_uid": "u", "observed_total_laps": 58, "has_live_race": True},
                    "saved": {"strategy_id": "str_bad_0001", "revision": 1, "total_laps": 58, "source": "telemetry",
                              "plans": [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [0]}], "active_plan": "A",
                              "saved_at": T0, "locked": True},
                    "draft": {"source": "telemetry", "total_laps": 58, "plans": [{"id": "A", "compounds": ["SOFT"], "pit_laps": [29]}], "revision_of": None, "updated_at": T0},
                    "conflict": {"id": "cf_bad_0001", "saved_total_laps": 58, "live_total_laps": 60, "live_session_uid": "u", "detected_at": T0, "notified": True}}
    (root / "state.json").write_text(json.dumps(broken_saved), encoding="utf-8")
    degraded = StrategyStore(root)
    snap = degraded.snapshot()
    assert snap["saved"] is None and snap["draft"] is None and snap["conflict"] is None
    # 未保存的修订草稿在加载时被清理；被锁定的合法 saved 保留
    (root / "state.json").write_text(json.dumps({
        "schema": 1, "scene": {"source": "telemetry", "session_uid": "u", "observed_total_laps": 58, "has_live_race": True,
                               "manual_total_laps": None, "track_id": None, "track_name": None},
        "saved": {"strategy_id": "str_good_0001", "revision": 1, "total_laps": 58, "source": "telemetry",
                  "plans": [_plan()], "active_plan": "B", "saved_at": T0, "locked": True},
        "draft": {"source": "telemetry", "total_laps": 58, "plans": [_plan()], "revision_of": None, "updated_at": T0},
        "conflict": None,
    }), encoding="utf-8")
    restored = StrategyStore(root).snapshot()
    assert restored["saved"]["strategy_id"] == "str_good_0001" and restored["saved"]["active_plan"] == "A"  # 无效 active 回落到 A
    assert restored["draft"] is None and restored["scene"]["has_live_race"] is False
    # 原子写：磁盘为合法 JSON，无残留临时文件
    restored_store = StrategyStore(root)
    restored_store.observe_live({"session_uid": "uid-y", "total_laps": 60})
    data = json.loads((root / "state.json").read_text(encoding="utf-8"))
    assert data["draft"]["source"] == "telemetry" and data["draft"]["total_laps"] == 60
    assert list(root.glob("*.tmp")) == [] and list(root.glob(".*.tmp")) == []


def test_strategy_routes_smoke(tmp_path: Path) -> None:
    async def run() -> None:
        events: list[dict] = []
        store = _store(tmp_path, events.append)
        holder: dict[str, dict | None] = {"live": None}
        app = web.Application()
        register_strategy_routes(app, store, lambda: holder["live"])
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        base = f"http://127.0.0.1:{server.port}"
        try:
            async with ClientSession() as session:
                async def get_state():
                    async with session.get(base + "/api/strategy") as resp:
                        assert resp.status == 200 and resp.content_type == "application/json"
                        assert resp.headers.get("Cache-Control") == "no-store"
                        body = await resp.json()
                        assert body["ok"] is True and "state" in body
                        return body["state"]

                async def post(path, payload=None, *, raw=None, empty=False):
                    kwargs = {}
                    if raw is not None:
                        kwargs["data"] = raw
                    elif empty:
                        pass
                    elif payload is not None:
                        kwargs["json"] = payload
                    async with session.post(base + path, **kwargs) as resp:
                        ctype = resp.headers.get("Content-Type", "")
                        assert "application/json" in ctype
                        return resp.status, await resp.json()

                # 1) 初始 GET：无 live、无草稿、无 saved
                state = await get_state()
                assert state["saved"] is None and state["draft"] is None and state["scene"]["source"] == "none"
                assert state["scene"]["has_live_race"] is False
                # 无来源时不能保存/编辑
                status, body = await post("/api/strategy/save", empty=True)
                assert status == 409 and body["ok"] is False and body["code"] == "no_source" and body["message"]
                status, body = await post("/api/strategy/draft", {"total_laps": 58, "plans": [_plan()]})
                assert status == 409 and body["ok"] is False and body["code"] == "no_source"
                # 2) 非法 JSON / 非对象 / 空 body / 越界 manual
                for bad_raw in ("{bad json", "[1, 2, 3]", "\"str\"", ""):
                    status, body = await post("/api/strategy/manual", raw=bad_raw)
                    assert status == 400 and body["ok"] is False and isinstance(body["message"], str) and body["message"]
                status, body = await post("/api/strategy/manual", {})
                assert status == 400 and body["ok"] is False and "总圈数" in body["message"]
                for bad_total in (0, 1, 1000, -5, 1.5, "58", None, True, [58]):
                    status, body = await post("/api/strategy/manual", {"total_laps": bad_total})
                    assert status == 400 and body["ok"] is False and body["code"] == "invalid_total_laps", (bad_total, status, body)
                assert (await get_state())["scene"]["source"] == "none"
                # 3) 合法 manual → 手动来源可编辑
                status, body = await post("/api/strategy/manual", {"total_laps": 58})
                assert status == 200 and body["ok"] is True and body["message"]
                assert body["state"]["scene"]["source"] == "manual" and body["state"]["draft"]["source"] == "manual"
                assert body["state"]["draft"]["total_laps"] == 58 and body["state"]["saved"] is None
                state = await get_state()
                assert state["scene"]["source"] == "manual" and state["scene"]["has_live_race"] is False
                # draft：缺 plans / 非法边界 / 错总圈数 → 400 ok false；草稿不变
                status, body = await post("/api/strategy/draft", {"total_laps": 58})
                assert status == 400 and body["ok"] is False
                status, body = await post("/api/strategy/draft", {"total_laps": 58, "plans": [_plan("A", ["SOFT", "MEDIUM"], [58])]})
                assert status == 400 and body["ok"] is False and "计划 A" in body["message"]
                status, body = await post("/api/strategy/draft", {"total_laps": 60, "plans": _two_plans(58)})
                assert status == 400 and body["ok"] is False and body["code"] == "total_locked"
                status, body = await post("/api/strategy/draft", raw="{not json")
                assert status == 400 and body["ok"] is False
                assert (await get_state())["draft"]["plans"] == default_plans(58)
                # 合法 draft
                plans = _three_plans(58)
                status, body = await post("/api/strategy/draft", {"total_laps": 58, "plans": plans})
                assert status == 200 and body["ok"] is True and body["state"]["draft"]["plans"] == plans
                # save 非法显式 plans → 400，不锁定
                status, body = await post("/api/strategy/save", {"total_laps": 58, "plans": [_plan("A", ["SOFT", "MEDIUM"], [0])]})
                assert status == 400 and body["ok"] is False and "计划 A" in body["message"]
                assert (await get_state())["saved"] is None
                # 4) 空 body save：保存已有草稿并锁定
                status, body = await post("/api/strategy/save", empty=True)
                assert status == 200 and body["ok"] is True and body["saved"] is True and body["state"]["saved"]["locked"] is True
                assert body["state"]["saved"]["plans"] == plans and body["state"]["draft"] is None
                saved1 = body["state"]["saved"]
                assert saved1["source"] == "manual" and saved1["total_laps"] == 58 and saved1["revision"] == 1
                # 锁定后：draft/save/manual 均 409
                status, body = await post("/api/strategy/draft", {"total_laps": 58, "plans": plans})
                assert status == 409 and body["ok"] is False and body["code"] == "locked" and "已保存并锁定" in body["message"]
                status, body = await post("/api/strategy/save", empty=True)
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                status, body = await post("/api/strategy/save", {"total_laps": 70, "plans": _two_plans(70)})
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                status, body = await post("/api/strategy/manual", {"total_laps": 70})
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                assert (await get_state())["saved"] == saved1
                # 无冲突时 revision → 409
                status, body = await post("/api/strategy/revision")
                assert status == 409 and body["ok"] is False and body["code"] == "revision_not_allowed"
                # cancel 在无修订时幂等成功
                status, body = await post("/api/strategy/revision/cancel")
                assert status == 200 and body["ok"] is True and body["state"]["saved"] == saved1
                # 5) 真实 live 圈数 60 到达（手动保存 58）→ 冲突；重复 GET 仅一次事件
                holder["live"] = {"session_uid": "uid-live-api", "total_laps": 60, "track_id": 10, "track_name": "上海国际赛车场"}
                state = await get_state()
                conflict = state["conflict"]
                assert conflict is not None and conflict["saved_total_laps"] == 58 and conflict["live_total_laps"] == 60
                assert conflict["live_session_uid"] == "uid-live-api" and conflict["notified"] is True
                assert state["saved"] == saved1 and state["scene"]["has_live_race"] is True
                assert len(events) == 1 and events[0]["type"] == "conflict_started"
                for _ in range(3):
                    again = await get_state()
                    assert again["conflict"]["id"] == conflict["id"] and len(events) == 1
                assert (await get_state())["saved"] == saved1
                # 冲突中未请求修订：编辑/保存仍 409
                status, body = await post("/api/strategy/draft", {"total_laps": 60, "plans": _two_plans(60)})
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                status, body = await post("/api/strategy/save", {"total_laps": 60, "plans": _two_plans(60)})
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                # 6) revision → 修订草稿；可取消再重来
                status, body = await post("/api/strategy/revision")
                assert status == 200 and body["ok"] is True
                draft = body["state"]["draft"]
                assert draft["source"] == "revision" and draft["total_laps"] == 60 and draft["revision_of"] == saved1["strategy_id"]
                assert body["state"]["saved"] == saved1 and body["state"]["conflict"]["id"] == conflict["id"]
                status, body = await post("/api/strategy/revision/cancel")
                assert status == 200 and body["ok"] is True
                assert body["state"]["draft"] is None and body["state"]["saved"] == saved1 and body["state"]["conflict"] is not None
                assert (await get_state())["conflict"]["id"] == conflict["id"] and len(events) == 1
                status, body = await post("/api/strategy/revision")
                assert status == 200 and body["state"]["draft"]["plans"] == saved1["plans"]
                # 修订草稿：错误总圈数 400；非法边界可存草稿但保存失败（旧 saved 不变）
                status, body = await post("/api/strategy/draft", {"total_laps": 58, "plans": _two_plans(58)})
                assert status == 400 and body["ok"] is False and body["code"] == "total_locked"
                bad_rev = [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [60]}, {"id": "B", "compounds": ["MEDIUM", "HARD"], "pit_laps": [20]}]
                status, body = await post("/api/strategy/draft", {"total_laps": 60, "plans": bad_rev})
                assert status == 200 and body["ok"] is True and body["state"]["draft"]["plans"] == bad_rev
                status, body = await post("/api/strategy/save", {"total_laps": 60, "plans": bad_rev})
                assert status == 400 and body["ok"] is False and "计划 A" in body["message"] and "60" in body["message"]
                assert (await get_state())["saved"] == saved1 and _history_files(tmp_path) == []
                # 修订保存：成功 revision 2，新总圈数生效、冲突清除
                new_plans = _two_plans(60)
                status, body = await post("/api/strategy/save", {"total_laps": 60, "plans": new_plans})
                assert status == 200 and body["ok"] is True and body["saved"] is True
                saved2 = body["state"]["saved"]
                assert saved2["revision"] == 2 and saved2["strategy_id"] == saved1["strategy_id"]
                assert saved2["total_laps"] == 60 and saved2["source"] == "telemetry" and saved2["plans"] == new_plans
                assert saved2["locked"] is True and saved2["active_plan"] == "A"
                assert body["state"]["conflict"] is None and body["state"]["draft"] is None
                assert len(events) == 1
                state = await get_state()
                assert state["conflict"] is None and state["saved"] == saved2
                # 再次普通保存 409
                status, body = await post("/api/strategy/save", empty=True)
                assert status == 409 and body["ok"] is False and body["code"] == "locked"
                # 只读 GET 不泄露草稿/API Key；state 顶层结构固定
                assert set(state) == {"schema", "scene", "saved", "draft", "conflict"}
                # 无效方法：GET 不存在的子路径返回 404（aiohttp 默认），不会触发写操作
                async with session.get(base + "/api/strategy/save") as resp:
                    assert resp.status == 405
        finally:
            await server.close()
    asyncio.run(run())


def test_route_get_survives_provider_exception_and_returns_snapshot(tmp_path: Path) -> None:
    async def run() -> None:
        store = _store(tmp_path)

        def bad_provider():
            raise RuntimeError("遥测服务暂时不可用")

        app = web.Application()
        register_strategy_routes(app, store, bad_provider)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        try:
            async with ClientSession() as session:
                async with session.get(f"http://127.0.0.1:{server.port}/api/strategy") as resp:
                    assert resp.status == 200
                    body = await resp.json()
                    assert body["ok"] is True and body["state"]["scene"]["has_live_race"] is False
                    assert body["state"]["saved"] is None
        finally:
            await server.close()
    asyncio.run(run())


def test_route_live_flow_draft_and_telemetry_conflict(tmp_path: Path) -> None:
    """路由层：真实正赛遥测直接给出约束；遥测来源保存后同场总圈数变化触发冲突。"""

    async def run() -> None:
        events: list[dict] = []
        store = _store(tmp_path, events.append)
        live = {"session_uid": "uid-tv", "total_laps": 58, "track_id": 10, "track_name": "上海国际赛车场"}
        app = web.Application()
        register_strategy_routes(app, store, lambda: live)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        base = f"http://127.0.0.1:{server.port}"
        try:
            async with ClientSession() as session:
                async with session.get(base + "/api/strategy") as resp:
                    body = await resp.json()
                    state = body["state"]
                    assert state["scene"]["source"] == "telemetry" and state["scene"]["has_live_race"] is True
                    assert state["draft"]["plans"] == default_plans(58) and state["saved"] is None
                # 有 live 时强制手动被拒
                async with session.post(base + "/api/strategy/manual", json={"total_laps": 60}) as resp:
                    assert resp.status == 409
                    body = await resp.json()
                    assert body["ok"] is False and body["code"] == "live_active"
                # 草稿不能改总圈数；显式 save 参数可以省略
                plans = _two_plans(58)
                async with session.post(base + "/api/strategy/draft", json={"total_laps": 59, "plans": plans}) as resp:
                    assert resp.status == 400
                async with session.post(base + "/api/strategy/draft", json={"total_laps": 58, "plans": plans}) as resp:
                    assert resp.status == 200
                async with session.post(base + "/api/strategy/save", json={}) as resp:
                    assert resp.status == 200
                    saved = (await resp.json())["state"]["saved"]
                    assert saved["source"] == "telemetry" and saved["total_laps"] == 58 and saved["locked"] is True
                # 遥测总圈数变化 → 冲突（只通知一次）
                live["total_laps"] = 60
                async with session.get(base + "/api/strategy") as resp:
                    state = (await resp.json())["state"]
                    assert state["conflict"] is not None and state["conflict"]["saved_total_laps"] == 58 and state["conflict"]["live_total_laps"] == 60
                    assert state["saved"] == saved
                for _ in range(2):
                    async with session.get(base + "/api/strategy") as resp:
                        body = await resp.json()
                        assert body["state"]["conflict"]["id"] == state["conflict"]["id"]
                assert len(events) == 1
                # 主 AI 用自己的后台 tick（直接 store.observe_live）先发现冲突时事件也只发一次：
                # 同 store 已通知 → 再直接调用不新增事件
                store.observe_live(live)
                assert len(events) == 1
        finally:
            await server.close()
    asyncio.run(run())


# =========================================================================== JS
def _run_node(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([NODE, *args], cwd=str(PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_strategy_js_syntax_and_core_logic() -> None:
    if not NODE:
        pytest.skip("未找到 node 可执行文件（可用环境变量 GRIDMIND_NODE 指定）")
    js = PROJECT_ROOT / "pitwall" / "static" / "strategy.js"
    checked = _run_node(["--check", str(js)])
    assert checked.returncode == 0, checked.stderr
    script = r"""
const assert = require('assert');
const s = require('./pitwall/static/strategy.js');
// 常量
assert.deepStrictEqual(s.COMPOUNDS, ['SOFT', 'MEDIUM', 'HARD', 'INTERMEDIATE', 'WET']);
assert.strictEqual(s.MIN_PLANS, 1); assert.strictEqual(s.MAX_PLANS, 4);
assert.strictEqual(s.MIN_STOPS, 1); assert.strictEqual(s.MAX_STOPS, 4);
assert.strictEqual(s.MIN_TOTAL_LAPS, 2); assert.strictEqual(s.MAX_TOTAL_LAPS, 999);
// 色块点击循环切胎
assert.strictEqual(s.cycleCompound('SOFT'), 'MEDIUM');
assert.strictEqual(s.cycleCompound('MEDIUM'), 'HARD');
assert.strictEqual(s.cycleCompound('HARD'), 'INTERMEDIATE');
assert.strictEqual(s.cycleCompound('INTERMEDIATE'), 'WET');
assert.strictEqual(s.cycleCompound('WET'), 'SOFT');
assert.strictEqual(s.cycleCompound('nope'), 'SOFT');
// 总圈数校验：同后端规则（整数 2..999，不接受字符串/布尔/小数/零/负/超大）
for (const good of [2, 58, 999, 58.0]) { const r = s.validateTotalLaps(good); assert.strictEqual(r.ok, true, String(good)); assert.strictEqual(r.value, Number(good)); }
for (const bad of [0, 1, -1, 1000, 1.5, 58.5, '58', 'abc', null, undefined, true, false, NaN, Infinity, [], {}]) {
  const r = s.validateTotalLaps(bad); assert.strictEqual(r.ok, false, String(bad)); assert.ok(r.message && r.message.length > 0);
}
// 默认边界 / 布局（与后端 default_pit_laps 一致）
assert.deepStrictEqual(s.defaultPitLaps(58, 1), [29]);
assert.deepStrictEqual(s.defaultPitLaps(58, 2), [20, 39]);
assert.deepStrictEqual(s.defaultPitLaps(2, 1), [1]);
assert.deepStrictEqual(s.defaultPitLaps(5, 4), [1, 2, 3, 4]);
assert.deepStrictEqual(s.defaultPitLaps(999, 4), s.defaultPitLaps(999, 4));
for (let t = 2; t <= 70; t++) {
  for (let n = 1; n <= Math.min(4, t - 1); n++) {
    const pits = s.defaultPitLaps(t, n);
    assert.strictEqual(pits.length, n);
    assert.strictEqual(pits[0] >= 1, true); assert.strictEqual(pits[pits.length - 1] <= t - 1, true);
    for (let i = 1; i < n; i++) assert.strictEqual(pits[i] > pits[i - 1], true);
    for (const k of pits) assert.strictEqual(Number.isInteger(k), true);
  }
}
assert.throws(() => s.defaultPitLaps(2, 2));
assert.throws(() => s.defaultPitLaps(58, 0));
// stint 区间
assert.deepStrictEqual(s.stintRanges(58, [29]).map(x => x.laps), [29, 29]);
assert.deepStrictEqual(s.stintRanges(10, [2, 5, 8]).map(x => [x.start, x.end, x.laps]), [[1, 2, 2], [3, 5, 3], [6, 8, 3], [9, 10, 2]]);
// 停站数增减：任何情况下结果都合法
function isValidPlan(total, plan) { return s.validatePlans(total, [plan]).ok; }
for (const total of [5, 10, 20, 58, 70]) {
  for (let start = 1; start <= 4; start++) {
    let plan = { id: 'A', compounds: s.defaultPitLaps(total, start).map(() => 'SOFT').concat('MEDIUM'), pit_laps: s.defaultPitLaps(total, start) };
    for (let target = 1; target <= 4; target++) {
      const resized = s.resizePlan(plan, target, total);
      assert.strictEqual(resized.compounds.length, target + 1, `total=${total} ${start}->${target}`);
      assert.strictEqual(resized.pit_laps.length, target);
      assert.strictEqual(isValidPlan(total, resized), true, `invalid resize total=${total} start=${start} target=${target} ${JSON.stringify(resized)}`);
    }
  }
}
// 增减具体语义镜像后端
assert.deepStrictEqual(s.resizePlan({id:'A', compounds:['SOFT','MEDIUM'], pit_laps:[29]}, 2, 58), {id:'A', compounds:['SOFT','SOFT','MEDIUM'], pit_laps:[14,29]});
assert.deepStrictEqual(s.resizePlan({id:'A', compounds:['SOFT','MEDIUM','HARD','INTERMEDIATE','WET'], pit_laps:[10,20,30,40]}, 2, 58), {id:'A', compounds:['SOFT','MEDIUM','HARD'], pit_laps:[10,20]});
// 包夹：k 的合法范围 [prev+1, next-1]
// 唯一一次进站：可在第 1–57 圈结束进站（首 stint ≥1 圈、末 stint ≥1 圈）
assert.deepStrictEqual(s.boundaryLimits(58, [29], 0), {min: 1, max: 57});
// 相邻约束：k_i ∈ [k_{i-1}+1, k_{i+1}-1]；最后一个为 [k_{n-1}+1, total-1]
assert.deepStrictEqual(s.boundaryLimits(58, [10, 30], 0), {min: 1, max: 29});
assert.deepStrictEqual(s.boundaryLimits(58, [10, 30], 1), {min: 11, max: 57});
assert.deepStrictEqual(s.boundaryLimits(58, [10, 20, 30, 40], 1), {min: 11, max: 29});
assert.deepStrictEqual(s.boundaryLimits(58, [10, 20, 30, 40], 2), {min: 21, max: 39});
assert.deepStrictEqual(s.boundaryLimits(58, [10, 20, 30, 40], 3), {min: 31, max: 57});
assert.strictEqual(s.clampBoundary(5, 1, 28), 5); assert.strictEqual(s.clampBoundary(0, 1, 28), 1); assert.strictEqual(s.clampBoundary(29, 1, 28), 28);
assert.strictEqual(s.clampBoundary(30, 30, 57), 30); assert.strictEqual(s.clampBoundary(2.6, 1, 28), 3);
// 校验错误定位到具体计划与具体原因
const bad = [{ id: 'A', compounds: ['SOFT', 'MEDIUM'], pit_laps: [58] }, { id: 'B', compounds: ['SOFT', 'MEDIUM'], pit_laps: [20] }];
const res = s.validatePlans(58, bad);
assert.strictEqual(res.ok, false); assert.strictEqual(res.errors[0].planIndex, 0); assert.strictEqual(res.errors[0].planId, 'A'); assert.ok(res.errors[0].message.includes('58'));
assert.strictEqual(s.validatePlans(58, [{ id: 'A', compounds: ['SOFT', 'MEDIUM'], pit_laps: [20] }]).ok, true);
const orderErr = s.validatePlans(58, [{id:'A', compounds:['SOFT','MEDIUM','HARD'], pit_laps:[30,30]}]); assert.strictEqual(orderErr.ok, false); assert.ok(orderErr.errors[0].message.includes('严格递增') || orderErr.errors[0].message.includes('重复'));
for (const [total, plans] of [[58, []], [58, [1,2,3,4,5].map(i => ({id:'ABCDE'[i], compounds:['SOFT','MEDIUM'], pit_laps:[29]}))], [58, [{id:'A', compounds:['SOFT','NOPE'], pit_laps:[29]}]], [2, [{id:'A', compounds:['SOFT','MEDIUM','HARD'], pit_laps:[1,2]}]]]) {
  assert.strictEqual(s.validatePlans(total, plans).ok, false);
}
// 计划自动命名
assert.deepStrictEqual(['A','B','C','D'].map((_, i) => s.planLetter(i)), ['A','B','C','D']);
assert.strictEqual(s.planCountLabel(2), '2 个计划');
// 源/标签
assert.strictEqual(s.COMPOUND_LABELS.SOFT, '软胎'); assert.strictEqual(s.COMPOUND_LABELS.MEDIUM, '中性胎'); assert.strictEqual(s.COMPOUND_LABELS.HARD, '硬胎');
assert.strictEqual(s.COMPOUND_LABELS.INTERMEDIATE, '半雨胎'); assert.strictEqual(s.COMPOUND_LABELS.WET, '全雨胎');
// 不引用外部资源，不向 DOM 写未转义 HTML / 不 eval（剥离注释后检查）
const fs = require('fs');
const src = fs.readFileSync('./pitwall/static/strategy.js', 'utf8');
const code = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
for (const banned of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function']) {
  assert.strictEqual(code.includes(banned), false, 'strategy.js must not contain ' + banned);
}
const external = src.match(/https?:\/\/(?!www\.w3\.org\/2000\/svg)[^\s'"`]+/g) || [];
assert.deepStrictEqual(external, []);
console.log('strategy.js core checks OK');
"""
    result = _run_node(["-e", script])
    assert result.returncode == 0, result.stderr or result.stdout
    assert "strategy.js core checks OK" in result.stdout


def test_strategy_page_assets_self_contained() -> None:
    static_dir = PROJECT_ROOT / "pitwall" / "static"
    html = (static_dir / "strategy.html").read_text(encoding="utf-8")
    css = (static_dir / "strategy.css").read_text(encoding="utf-8")
    js = (static_dir / "strategy.js").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/strategy.css">' in html
    assert '<script src="/strategy.js" defer></script>' in html
    assert 'href="/"' in html and "返回赛控台" in html
    assert "<title>比赛策略 · GRIDMIND</title>" in html
    assert "比赛策略" in html and "POSSIBLE RACE STRATEGIES" not in html.upper()
    for banned in ("POSSIBLE RACE STRATEGIES", "//cdn", "@import", "url(http", 'src="http', 'href="http'):
        assert banned not in html.upper() and banned not in css and banned not in js
    import re as _re
    for text in (html, js):
        external = [u for u in _re.findall(r"https?://[^\s\"'<>)]+", text) if not u.startswith("http://www.w3.org/2000/svg")]
        assert external == [], external
    js_code = _re.sub(r"/\*.*?\*/", "", js, flags=_re.S)
    js_code = _re.sub(r"(?m)^\s*//.*$", "", js_code)
    for banned in ("innerHTML", "eval(", "new Function"):
        assert banned not in js_code
    # 必备中文文案
    for text in ("比赛策略", "强制设置模式", "目前尚未检测到正在进行正赛，请进入正赛", "保存并锁定", "已保存并锁定", "重新修改策略", "取消修订", "当前计划"):
        assert text in html or text in js, text


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
