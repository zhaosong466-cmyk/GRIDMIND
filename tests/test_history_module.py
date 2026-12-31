"""模块 H（历史会话）纯单测 + 路由冒烟 + JS 语法/纯函数检查。

所有数据都建在 pytest 的 ``tmp_path`` 下，不读取也不触碰真实 ``data/``。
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

from pitwall.history import (
    ARCHIVE_REASON_LABELS,
    CATEGORY_LABELS,
    DEFAULT_HISTORY_DIR,
    ConversationStore,
    classify_session_type,
    default_phase_label,
    is_valid_record_id,
    register_history_routes,
    strip_control_markers,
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

SUMMARY_FIELDS = {
    "id", "group", "category_label", "phase_label", "session_uid", "track_id", "track_name",
    "driver_name", "team_name", "started_at", "ended_at", "message_count", "archive_reason",
    "archive_reason_label",
}

T0 = 1_798_720_000.0


def _meta(uid="u-quali", type_id=5, *, now=T0, **extra):
    data = {"session_uid": uid, "session_type_id": type_id, "now": now}
    data.update(extra)
    return data


def _msg(mid, role="user", text="hello", **extra):
    data = {"id": mid, "role": role, "kind": "reply", "text": text, "created_at": T0 + 10}
    data.update(extra)
    return data


def _store(tmp_path: Path) -> ConversationStore:
    return ConversationStore(tmp_path / "history")


# --------------------------------------------------------------------------- H4-1
def test_fresh_store_has_no_active_and_no_sessions(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.restore_active() is None
    assert store.snapshot_active() is None
    assert store.list_sessions() == []
    assert store.get_session("his_does_not_exist") is None
    assert not store.active_path.exists()
    assert store.root == tmp_path / "history"
    assert DEFAULT_HISTORY_DIR == PROJECT_ROOT / "data" / "history"


# --------------------------------------------------------------------------- H4-2
def test_active_survives_restart_without_archiving(tmp_path: Path) -> None:
    store = _store(tmp_path)
    res = store.observe_telemetry(_meta("u1", 6, now=T0, phase_label="排位赛 Q2", track_id=10, track_name="上海国际赛车场",
                                         driver_name="Player One", team_name="Ferrari", car_number=11, total_laps=58))
    assert res["created"] is True and res["bound"] is True
    active_id = res["active"]["id"]
    assert is_valid_record_id(active_id)

    store.append_message(_msg("m-user", "user", "Q2 还剩几分钟？", source="voice", created_at=T0 + 10))
    store.append_message({"id": "m-eng", "role": "assistant", "kind": "reply", "text": "", "pending": True,
                          "created_at": T0 + 11, "meta": {"source": "voice", "gear": "standard"}})
    # 流式回答：中间片段为空文本更新、随后完成
    store.update_message("m-eng", text="还有 6 分钟，先保证一圈有效成绩。")
    snapshot_mid = store.snapshot_active()
    assert snapshot_mid["messages"][1]["pending"] is True and snapshot_mid["messages"][1]["text"]
    store.update_message("m-eng", text="还有 6 分钟，先保证一圈有效成绩。", pending=False, meta={"source": "voice", "gear": "standard"})
    store.update_message("does-not-exist", text="ignored")  # 找不到 id 静默忽略

    # 新实例指向同目录：仍恢复完整 active 与消息，退出语义不归档
    reloaded = ConversationStore(tmp_path / "history")
    active = reloaded.restore_active()
    assert active is not None and active["id"] == active_id
    assert active["status"] == "active"
    assert active["group"] == "qualifying" and active["category_label"] == "排位赛"
    assert active["session_uid"] == "u1" and active["phase_label"] == "排位赛 Q2"
    assert active["phases"] == ["排位赛 Q2"]
    assert active["track_id"] == 10 and active["track_name"] == "上海国际赛车场"
    assert active["driver_name"] == "Player One" and active["team_name"] == "Ferrari" and active["car_number"] == 11
    assert active["total_laps"] == 58
    assert active["started_at"] == T0 and active["updated_at"] >= T0
    assert len(active["messages"]) == 2
    user, eng = active["messages"]
    assert user["role"] == "user" and user["source"] == "voice" and user["text"] == "Q2 还剩几分钟？"
    assert user["time"] and user["kind"] == "reply"
    assert eng["role"] == "assistant" and eng["pending"] is False and eng["text"].startswith("还有 6 分钟")
    assert eng["interrupted"] is False and eng["finished_at"] is not None
    assert eng["meta"]["gear"] == "standard" and eng["source"] == "voice"

    # active 不是归档：列表为空、按 id 取不到，重启多次也一样
    assert reloaded.list_sessions() == []
    assert reloaded.get_session(active_id) is None
    assert store.list_sessions() == []
    assert ConversationStore(tmp_path / "history").restore_active()["messages"][1]["text"].startswith("还有 6 分钟")


# --------------------------------------------------------------------------- H4-3
def test_same_uid_qualifying_phases_merge_into_one_active(tmp_path: Path) -> None:
    store = _store(tmp_path)
    r5 = store.observe_telemetry(_meta("uid-q", 5, now=T0))
    aid = store.snapshot_active()["id"]
    store.append_message(_msg("q1", text="Q1 提问"))
    r6 = store.observe_telemetry(_meta("uid-q", 6, now=T0 + 600))
    r7 = store.observe_telemetry(_meta("uid-q", 7, now=T0 + 1200))
    active = store.snapshot_active()
    assert active["id"] == aid and r5["active"]["id"] == aid and r6["created"] is False and r7["created"] is False
    assert r6["phase_added"] is True and r7["phase_added"] is True and r7["archived"] is None
    assert active["group"] == "qualifying" and active["category_label"] == "排位赛"
    assert active["phases"] == ["排位赛 Q1", "排位赛 Q2", "排位赛 Q3"]
    assert active["phase_type_id"] == 7 and active["phase_label"] == "排位赛 Q3"
    assert [m["text"] for m in active["messages"]] == ["Q1 提问"]
    assert store.list_sessions() == []
    # 重复同一遥测：无变化、不重写 phases、不重复追加
    before = store.active_path.read_text(encoding="utf-8")
    r_same = store.observe_telemetry(_meta("uid-q", 7, now=T0 + 1300))
    assert r_same["changed"] is False and r_same["metadata_updated"] is False and r_same["phase_added"] is False
    assert store.active_path.read_text(encoding="utf-8") == before
    # 调用方显式 phase_label 优先，且同样不重复
    store.observe_telemetry(_meta("uid-q", 7, now=T0 + 1400, phase_label="排位赛 Q3 飞驰圈"))
    store.observe_telemetry(_meta("uid-q", 7, now=T0 + 1450, phase_label="排位赛 Q3 飞驰圈"))
    assert store.snapshot_active()["phases"] == ["排位赛 Q1", "排位赛 Q2", "排位赛 Q3", "排位赛 Q3 飞驰圈"]
    assert store.snapshot_active()["id"] == aid


@pytest.mark.parametrize(
    ("types", "group", "labels"),
    [
        ((1, 2, 3, 4), "practice", ["练习赛 P1", "练习赛 P2", "练习赛 P3", "短练习赛"]),
        ((10, 11, 12, 13, 14), "sprint_qualifying",
         ["冲刺排位赛 Q1", "冲刺排位赛 Q2", "冲刺排位赛 Q3", "短冲刺排位赛", "单圈冲刺排位赛"]),
        ((15, 16, 17), "race", ["正赛", "正赛 R2", "正赛 R3"]),
    ],
)
def test_same_uid_same_group_merges_every_category(tmp_path: Path, types, group, labels) -> None:
    store = _store(tmp_path)
    first = store.observe_telemetry(_meta("uid-x", types[0], now=T0))
    aid = first["active"]["id"]
    for offset, type_id in enumerate(types[1:], start=1):
        res = store.observe_telemetry(_meta("uid-x", type_id, now=T0 + offset * 100))
        assert res["archived"] is None and res["created"] is False
    active = store.snapshot_active()
    assert active["id"] == aid and active["group"] == group
    assert active["category_label"] == CATEGORY_LABELS[group]
    assert active["phases"] == labels
    assert active["phase_label"] == labels[-1]
    assert active["phase_type_id"] == types[-1]
    assert store.list_sessions() == []


def test_time_trial_and_unknown_types(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-tt", 18, now=T0))
    active = store.snapshot_active()
    assert active["group"] == "time_trial" and active["category_label"] == "计时赛" and active["phase_label"] == "计时赛"
    store.observe_telemetry(_meta("uid-unk", 0, now=T0 + 50))
    archived = store.list_sessions()
    assert len(archived) == 0  # 旧记录为空 → 不归档
    # 无 session_type_id 的新 active → unknown 类别
    store2 = _store(tmp_path / "b")
    store2.observe_telemetry({"session_uid": "uid-none", "now": T0})
    a = store2.snapshot_active()
    assert a["group"] == "unknown" and a["category_label"] == "未知会话"
    assert a["phase_type_id"] is None and a["phases"] == [] and a["phase_label"] == ""


# --------------------------------------------------------------------------- H4-4
def test_same_uid_category_change_archives_as_category_changed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-1", 6, now=T0, track_id=10, track_name="上海国际赛车场", driver_name="Player One",
                                  team_name="Ferrari", car_number=11))
    store.append_message(_msg("quali-1", text="Q2 最后一圈"))
    old_id = store.snapshot_active()["id"]
    res = store.observe_telemetry(_meta("uid-1", 15, now=T0 + 900))
    assert res["archive_reason"] == "category_changed" and res["created"] is True
    archived = res["archived"]
    assert archived["id"] == old_id and archived["status"] == "archived"
    assert archived["archive_reason"] == "category_changed" and archived["archive_reason_label"] == "切换比赛阶段"
    assert archived["group"] == "qualifying" and archived["ended_at"] == T0 + 900
    assert [m["text"] for m in archived["messages"]] == ["Q2 最后一圈"]
    fresh = store.snapshot_active()
    assert fresh["id"] != old_id and fresh["status"] == "active" and fresh["messages"] == []
    assert fresh["group"] == "race" and fresh["category_label"] == "正赛" and fresh["phase_label"] == "正赛"
    assert fresh["session_uid"] == "uid-1" and fresh["started_at"] == T0 + 900
    # 同一场次内类别切换：环境元数据从旧记录继承
    assert fresh["driver_name"] == "Player One" and fresh["track_name"] == "上海国际赛车场" and fresh["car_number"] == 11
    listed = store.list_sessions()
    assert [s["id"] for s in listed] == [old_id]
    assert listed[0]["archive_reason"] == "category_changed" and listed[0]["message_count"] == 1
    full = store.get_session(old_id)
    assert full["messages"][0]["text"] == "Q2 最后一圈" and full["driver_name"] == "Player One"
    assert store.get_session(fresh["id"]) is None


def test_sprint_qualifying_to_race_archives_as_category_changed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for offset, type_id in enumerate((10, 11, 12)):
        store.observe_telemetry(_meta("uid-sprint", type_id, now=T0 + offset * 300, driver_name="Sprint Driver"))
        if type_id == 11:
            store.append_message(_msg("sq-msg", text="SQ2 出场圈"))
    old_id = store.snapshot_active()["id"]
    res = store.observe_telemetry(_meta("uid-sprint", 15, now=T0 + 1000))
    assert res["archive_reason"] == "category_changed"
    archived = res["archived"]
    assert archived["group"] == "sprint_qualifying" and archived["category_label"] == "冲刺排位赛"
    assert archived["phases"] == ["冲刺排位赛 Q1", "冲刺排位赛 Q2", "冲刺排位赛 Q3"]
    assert archived["phase_label"] == "冲刺排位赛 Q3"
    active = store.snapshot_active()
    assert active["id"] != old_id and active["group"] == "race" and active["category_label"] == "正赛"
    assert active["session_uid"] == "uid-sprint" and active["phase_type_id"] == 15
    assert active["messages"] == [] and active["driver_name"] == "Sprint Driver"
    sessions = store.list_sessions()
    assert len(sessions) == 1 and sessions[0]["id"] == old_id
    assert sessions[0]["group"] == "sprint_qualifying" and sessions[0]["message_count"] == 1


# --------------------------------------------------------------------------- H4-5
def test_different_uid_same_category_archives_as_new_session(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-A", 15, now=T0, driver_name="Driver A", track_name="上海国际赛车场"))
    store.append_message(_msg("race-a", text="A 场的问题"))
    old_id = store.snapshot_active()["id"]
    res = store.observe_telemetry(_meta("uid-B", 15, now=T0 + 86400, driver_name="Driver B", track_name="摩纳哥"))
    assert res["archive_reason"] == "new_session" and res["created"] is True and res["bound"] is True
    archived = res["archived"]
    assert archived["id"] == old_id and archived["archive_reason"] == "new_session"
    assert archived["archive_reason_label"] == "新会话" and archived["group"] == "race"
    fresh = store.snapshot_active()
    assert fresh["id"] != old_id and fresh["session_uid"] == "uid-B" and fresh["driver_name"] == "Driver B"
    assert fresh["track_name"] == "摩纳哥" and fresh["messages"] == [] and fresh["group"] == "race"
    # 不同 UID 不继承旧环境元数据
    assert fresh["started_at"] == T0 + 86400
    listed = store.list_sessions()
    assert len(listed) == 1 and listed[0]["id"] == old_id
    # 空记录切换不产生归档垃圾
    store.observe_telemetry(_meta("uid-C", 15, now=T0 + 90000, driver_name="Driver C"))
    assert len(store.list_sessions()) == 1  # uid-B 无消息，不写历史
    assert store.snapshot_active()["session_uid"] == "uid-C"


def test_uid_none_only_updates_metadata_and_binds_later(tmp_path: Path) -> None:
    store = _store(tmp_path)
    r = store.observe_telemetry({"session_type_id": 1, "now": T0, "driver_name": "No UID Driver"})
    assert r["created"] is True and r["bound"] is False
    aid = store.snapshot_active()["id"]
    assert store.snapshot_active()["session_uid"] is None and store.snapshot_active()["group"] == "practice"
    store.append_message(_msg("u1", text="还没绑定 UID 时的提问"))
    # session_uid=None：只更新元数据，不切换、不归档
    r2 = store.observe_telemetry({"session_type_id": 2, "phase_label": "练习赛 P2 长距离", "now": T0 + 60,
                                  "track_id": 7, "track_name": "银石赛道"})
    active = store.snapshot_active()
    assert active["id"] == aid and active["session_uid"] is None and r2["archived"] is None and r2["bound"] is False
    assert active["group"] == "practice" and active["phase_label"] == "练习赛 P2 长距离"
    assert active["phases"] == ["练习赛 P1", "练习赛 P2 长距离"]
    assert active["track_id"] == 7 and active["track_name"] == "银石赛道"
    assert [m["text"] for m in active["messages"]] == ["还没绑定 UID 时的提问"]
    # 首次带 UID 的遥测：绑定当前场次并更新类别/阶段，消息保留
    r3 = store.observe_telemetry(_meta("uid-live", 6, now=T0 + 120))
    active = store.snapshot_active()
    assert r3["bound"] is True and r3["created"] is False and r3["archived"] is None
    assert active["id"] == aid and active["session_uid"] == "uid-live"
    assert active["group"] == "qualifying" and active["category_label"] == "排位赛"
    assert active["phases"][-1] == "排位赛 Q2"
    assert [m["text"] for m in active["messages"]] == ["还没绑定 UID 时的提问"]
    assert store.list_sessions() == []


# --------------------------------------------------------------------------- H4-6
def test_mark_session_end_archives_as_session_ended(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-end", 15, now=T0, driver_name="End Driver"))
    store.append_message(_msg("e1", text="比赛结束前的对话"))
    aid = store.snapshot_active()["id"]
    archived = store.mark_session_end()
    assert archived is not None and archived["id"] == aid
    assert archived["archive_reason"] == "session_ended" and archived["archive_reason_label"] == "比赛结束"
    assert archived["ended_at"] > T0 and archived["messages"][0]["text"] == "比赛结束前的对话"
    assert store.snapshot_active() is None and store.restore_active() is None
    assert not store.active_path.exists()
    assert store.mark_session_end() is None  # 已无 active
    listed = store.list_sessions()
    assert [s["id"] for s in listed] == [aid]
    assert store.get_session(aid)["messages"][0]["id"] == "e1"

    # 空记录策略：无消息的 active 被忽略并清除，不写历史；仅有空流式占位的也一样
    store.observe_telemetry(_meta("uid-empty", 15, now=T0 + 5000))
    assert store.mark_session_end() is None
    assert [s["id"] for s in store.list_sessions()] == [aid]  # 不会多出空记录
    assert store.snapshot_active() is None
    store.observe_telemetry(_meta("uid-empty2", 15, now=T0 + 6000))
    store.append_message({"id": "ghost", "role": "assistant", "text": "", "pending": True})
    assert store.mark_session_end() is None
    assert [s["id"] for s in store.list_sessions()] == [aid]
    assert store.snapshot_active() is None


def test_rotate_for_reset_archives_manual_reset_and_creates_new_active(tmp_path: Path) -> None:
    store = _store(tmp_path)
    # 即使尚未绑定遥测、甚至尚未收到任何遥测，只要 active 有消息就归档为 manual_reset
    store.append_message(_msg("plain-1", "user", "没有遥测也能聊的问题", source="text"))
    store.append_message(_msg("plain-2", "assistant", "当然可以。", kind="reply"))
    old_id = store.snapshot_active()["id"]
    assert store.snapshot_active()["session_uid"] is None
    archived = store.rotate_for_reset(now=T0 + 50)
    assert archived is not None and archived["id"] == old_id
    assert archived["archive_reason"] == "manual_reset" and archived["archive_reason_label"] == "手动重置对话"
    assert archived["status"] == "archived" and archived["ended_at"] == T0 + 50
    assert [m["text"] for m in archived["messages"]] == ["没有遥测也能聊的问题", "当然可以。"]
    fresh = store.snapshot_active()
    assert fresh is not None and fresh["id"] != old_id and fresh["status"] == "active"
    assert fresh["messages"] == [] and fresh["group"] == "unknown" and fresh["session_uid"] is None
    assert fresh["started_at"] == T0 + 50 and fresh["archive_reason"] is None
    listed = store.list_sessions()
    assert len(listed) == 1 and listed[0]["archive_reason"] == "manual_reset"
    assert listed[0]["archive_reason_label"] == "手动重置对话"
    assert ARCHIVE_REASON_LABELS["manual_reset"] == "手动重置对话"
    # 新 active 独立：重启后恢复的是空白新 active
    restarted = ConversationStore(tmp_path / "history")
    assert restarted.restore_active()["id"] == fresh["id"]
    assert restarted.restore_active()["messages"] == []
    assert len(restarted.list_sessions()) == 1
    # 空 active 重置：不写历史，但仍新建空白 active
    again = store.rotate_for_reset(now=T0 + 60)
    assert again is None and len(store.list_sessions()) == 1
    blank2 = store.snapshot_active()
    assert blank2["id"] != fresh["id"] and blank2["messages"] == []


def test_manual_reset_inside_race_keeps_old_record_and_new_active_binds_same_uid(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-race", 15, now=T0, driver_name="Race Driver"))
    store.append_message(_msg("before-reset", text="重置前的问题"))
    old_id = store.snapshot_active()["id"]
    archived = store.rotate_for_reset(now=T0 + 300)
    assert archived["archive_reason"] == "manual_reset" and archived["id"] == old_id
    new_active = store.snapshot_active()
    assert new_active["id"] != old_id and new_active["messages"] == [] and new_active["session_uid"] is None
    # 随后主 AI 在新对话中追加消息；比赛仍在进行，同一 UID 的遥测到达应绑定新 active 而非再归档
    store.append_message(_msg("after-reset", text="重置后的新问题"))
    res = store.observe_telemetry(_meta("uid-race", 15, now=T0 + 420, driver_name="Race Driver", track_name="蒙扎"))
    assert res["bound"] is True and res["created"] is False and res["archived"] is None
    bound = store.snapshot_active()
    assert bound["id"] == new_active["id"] and bound["session_uid"] == "uid-race"
    assert bound["group"] == "race" and bound["category_label"] == "正赛"
    assert [m["text"] for m in bound["messages"]] == ["重置后的新问题"]
    assert bound["track_name"] == "蒙扎"
    listed = store.list_sessions()
    assert len(listed) == 1 and listed[0]["id"] == old_id and listed[0]["archive_reason"] == "manual_reset"
    # 之后真正的新一场（UID 变化）仍按 new_session 归档手动重置后的新记录
    store.observe_telemetry(_meta("uid-next", 15, now=T0 + 900, driver_name="Next Driver"))
    reasons = sorted(s["archive_reason"] for s in store.list_sessions())
    assert reasons == ["manual_reset", "new_session"]


# --------------------------------------------------------------------------- H4-7
def test_hidden_invalid_and_control_marker_messages(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-s", 15, now=T0))
    store.append_message(_msg("ok-1", "user", "正常问题"))
    store.append_message(_msg("hidden-1", "assistant", "隐藏的内部思考", hidden_from_player=True))
    store.append_message(_msg("bad-role", "tool", "工具调用"))
    store.append_message(_msg("empty-1", "assistant", ""))
    store.append_message(_msg("empty-2", "assistant", "   \n\t  "))
    store.append_message(_msg("controls-only", "assistant", "<plan_switch>B</plan_switch>[[PLAN_SWITCH:B]]"))
    store.append_message(_msg("cleaned-1", "assistant",
                              "好的<plan_switch>B</plan_switch>，[[PLAN_SWITCH:A]]就按计划执行。<|im_start|>[CTRL:plan=C]【GRIDMIND：x】{{set_plan:B}}<<SET_PLAN B>>⟦secret⟧"))
    store.append_message(_msg("cleaned-2", "system", "系统提示 <gm_control>{\"plan\":\"D\"}</gm_control> 已记录", kind="alert"))
    store.append_message(_msg("ok-1", "user", "重复 ID 应忽略"))
    store.append_message("not a dict")  # type: ignore[arg-type]
    store.append_message({"role": "user", "text": "缺少 id 自动生成"})
    messages = store.snapshot_active()["messages"]
    ids = [m["id"] for m in messages]
    assert "hidden-1" not in ids and "bad-role" not in ids and "empty-1" not in ids and "empty-2" not in ids
    assert "controls-only" not in ids and ids.count("ok-1") == 1
    assert len([m for m in messages if m["text"] == "正常问题"]) == 1
    cleaned = next(m for m in messages if m["id"] == "cleaned-1")
    assert "好的" in cleaned["text"] and "就按计划执行。" in cleaned["text"]
    for marker in ("plan_switch", "PLAN_SWITCH", "im_start", "CTRL", "GRIDMIND", "set_plan", "SET_PLAN", "secret", "⟦"):
        assert marker not in cleaned["text"]
    cleaned2 = next(m for m in messages if m["id"] == "cleaned-2")
    assert "gm_control" not in cleaned2["text"] and "系统提示" in cleaned2["text"] and "已记录" in cleaned2["text"]
    auto = next(m for m in messages if m["text"] == "缺少 id 自动生成")
    assert auto["id"].startswith("msg_") and auto["role"] == "user" and auto["kind"] == "reply"
    # 被隐藏的 update 也要移除
    store.update_message("ok-1", hidden_from_player=True)
    assert all(m["id"] != "ok-1" for m in store.snapshot_active()["messages"])
    # 一气呵成的纯控制文本不会留空壳
    assert all(m["text"] for m in store.snapshot_active()["messages"])


def test_message_text_normalization_and_control_marker_helper() -> None:
    assert strip_control_markers("你好<<SET_PLAN B>>世界").strip().count("SET_PLAN") == 0
    store_text = "  第一行\r\n\r\n\r\n\r\n第二行   a\t\tb  "
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        store = ConversationStore(Path(d))
        store.append_message({"id": "t1", "role": "assistant", "text": store_text})
        text = store.snapshot_active()["messages"][0]["text"]
        assert "\r" not in text and text.split("\n")[0] == "第一行"
        assert "第二行 a b" in text
        # 普通文本里的尖括号/数学符号不受影响
        store.append_message({"id": "t2", "role": "user", "text": "如果 a < b 且 c > d，圈速 < 1:30"})
        assert store.snapshot_active()["messages"][1]["text"] == "如果 a < b 且 c > d，圈速 < 1:30"


def test_secrets_and_untrusted_fields_are_never_persisted(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-sec", 15, now=T0))
    store.append_message({
        "id": "sec-1", "role": "assistant", "kind": "reply", "text": "已收到。", "created_at": T0 + 5,
        "llm_api_key": "sk-top-level-secret", "api_key": "sk-another-secret", "authorization": "Bearer top-secret-token",
        "raw_response": {"api_key": "sk-nested-response"},
        "meta": {
            "gear": "standard", "source": "text", "latency_ms": 420, "max_tokens": 2048,
            "llm_api_key": "sk-meta-secret", "apiKey": "sk-camel-secret", "nested": {"access_token": "tok-nested", "ok": True, "keep": 3},
            "authorization": "Bearer meta-token", "password": "p@ss", "list": [{"client_secret": "s", "fine": "ok"}],
        },
    })
    raw = store.active_path.read_text(encoding="utf-8")
    for secret in ("sk-top-level-secret", "sk-another-secret", "top-secret-token", "sk-nested-response", "sk-meta-secret",
                   "sk-camel-secret", "tok-nested", "meta-token", "p@ss", "llm_api_key", "api_key", "apiKey",
                   "authorization", "password", "client_secret", "access_token"):
        assert secret not in raw
    msg = store.snapshot_active()["messages"][0]
    assert msg["meta"]["gear"] == "standard" and msg["meta"]["latency_ms"] == 420 and msg["meta"]["max_tokens"] == 2048
    assert msg["meta"]["nested"] == {"ok": True, "keep": 3}
    assert msg["meta"]["list"] == [{"fine": "ok"}]
    assert "raw_response" not in msg and "llm_api_key" not in msg
    # 隐藏/额外字段不会被复制
    assert set(msg) == {"id", "role", "kind", "source", "text", "created_at", "time", "pending", "interrupted", "finished_at", "meta"}


def test_update_message_edge_cases(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.update_message("nothing", text="x")  # 无 active 也静默
    store.append_message(_msg("p1", "assistant", "", pending=True, created_at=T0 + 1))
    pending = store.snapshot_active()["messages"][0]
    assert pending["pending"] is True and pending["text"] == ""
    # 被取消且没有任何文本的占位在 pending=False 后移除
    store.update_message("p1", pending=False, interrupted=True)
    assert store.snapshot_active()["messages"] == []
    # 有文本的流式消息：结束时自动补 finished_at；interrupted 可更新；meta 合并
    store.append_message(_msg("p2", "assistant", "第一段", pending=True, created_at=T0 + 2))
    store.update_message("p2", text="第一段，第二段", meta={"gear": "detailed"})
    store.update_message("p2", pending=False, interrupted=True)
    msg = store.snapshot_active()["messages"][0]
    assert msg["text"] == "第一段，第二段" and msg["pending"] is False and msg["interrupted"] is True
    assert msg["finished_at"] is not None and msg["meta"]["gear"] == "detailed"
    store.update_message("p2", meta={"latency_ms": 300})
    assert store.snapshot_active()["messages"][0]["meta"] == {"gear": "detailed", "latency_ms": 300}
    # 更新为纯控制标记：最终空文本且 pending=False → 移除；pending=True → 保留空占位
    store.update_message("p2", text="<plan_switch>A</plan_switch>")
    assert store.snapshot_active()["messages"] == []
    # 归档时 pending 占位不进入记录
    store.append_message(_msg("keep", "user", "保留这条"))
    store.append_message(_msg("dropped", "assistant", "", pending=True))
    store.append_message({"id": "streaming", "role": "assistant", "text": "流式中途归档的半截回答", "pending": True})
    archived = store.mark_session_end()
    ids = [m["id"] for m in archived["messages"]]
    assert ids == ["keep", "streaming"]
    streamed = archived["messages"][1]
    assert streamed["pending"] is False and streamed["interrupted"] is True and streamed["finished_at"] is not None


# --------------------------------------------------------------------------- H4-8
def test_history_keeps_more_than_160_messages(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-long", 15, now=T0, driver_name="Long Driver"))
    for i in range(205):
        role = "user" if i % 2 == 0 else "assistant"
        store.append_message(_msg(f"m-{i:03d}", role, f"第 {i} 条消息", created_at=T0 + i))
    active = store.snapshot_active()
    assert len(active["messages"]) == 205
    assert [m["id"] for m in active["messages"][:3]] == ["m-000", "m-001", "m-002"]
    archived = store.mark_session_end()
    assert len(archived["messages"]) == 205  # store 从不按 160 条裁剪
    assert [m["id"] for m in archived["messages"]] == [f"m-{i:03d}" for i in range(205)]
    assert archived["messages"][-1]["text"] == "第 204 条消息"
    full = store.get_session(archived["id"])
    assert len(full["messages"]) == 205 and full["messages"][0]["id"] == "m-000"
    summary = store.list_sessions()[0]
    assert summary["message_count"] == 205


# --------------------------------------------------------------------------- H4-9
def test_summary_fields_grouping_unknowns_and_copies(tmp_path: Path) -> None:
    store = _store(tmp_path)
    # 第一场：有完整元数据（含赛道）
    store.observe_telemetry(_meta("uid-full", 15, now=T0, track_id=14, track_name="美洲赛道", driver_name="Player One",
                                  team_name="Ferrari", car_number=11, total_laps=56))
    store.append_message(_msg("full-1", "user", "问题一"))
    store.append_message(_msg("full-2", "system", "提示", kind="info"))
    store.mark_session_end()
    # 第二场：未知车手、只有 track_id、未知类别（类型 99）
    store.observe_telemetry(_meta("uid-unknown", 99, now=T0 + 1000, track_id=25))
    store.append_message(_msg("unk-1", "user", "未知车手的问题"))
    store.mark_session_end()
    # 第三场：连 track_id 都没有
    store.observe_telemetry({"session_uid": "uid-bare", "session_type_id": 18, "now": T0 + 2000})
    store.append_message(_msg("bare-1", "assistant", "计时赛提示"))
    store.mark_session_end()

    listed = store.list_sessions()
    assert len(listed) == 3
    assert [s["ended_at"] for s in listed] == sorted([s["ended_at"] for s in listed], reverse=True)
    by_driver = {s["driver_name"]: s for s in listed}
    full = by_driver["Player One"]
    assert SUMMARY_FIELDS <= set(full)
    assert full["group"] == "race" and full["category_label"] == "正赛" and full["phase_label"] == "正赛"
    assert full["session_uid"] == "uid-full" and full["track_id"] == 14 and full["track_name"] == "美洲赛道"
    assert full["team_name"] == "Ferrari" and full["started_at"] == T0 and full["ended_at"] >= T0
    assert full["message_count"] == 2 and full["archive_reason"] == "session_ended"
    assert full["archive_reason_label"] == "比赛结束"
    unknown = by_driver[None]  # 不知道就保持 None，不编造车手/赛道名
    assert unknown["driver_name"] is None and unknown["team_name"] is None and unknown["track_name"] is None
    assert unknown["track_id"] == 25 and unknown["group"] == "unknown" and unknown["category_label"] == "未知会话"
    assert unknown["message_count"] == 1
    unknown_sessions = [s for s in listed if s["driver_name"] is None]
    assert len(unknown_sessions) == 2
    bare = next(s for s in unknown_sessions if s["session_uid"] == "uid-bare")
    assert bare["track_id"] is None and bare["track_name"] is None and bare["total_laps"] is None
    assert bare["group"] == "time_trial" and bare["category_label"] == "计时赛"

    # 返回的都是副本：外部修改不会污染 store 或磁盘
    first = store.list_sessions()
    first[0]["driver_name"] = "被篡改"
    first[0]["id"] = "his_hacked"
    assert store.list_sessions()[0]["driver_name"] != "被篡改"
    detail = store.get_session(full["id"])
    detail["messages"].clear()
    detail["phases"].append("伪造阶段")
    again = store.get_session(full["id"])
    assert len(again["messages"]) == 2 and again["messages"][0]["text"] == "问题一"
    assert "伪造阶段" not in again["phases"]
    snap = store.observe_telemetry(_meta("uid-live", 15, now=T0 + 5000, driver_name="Live"))["active"]
    snap["driver_name"] = "篡改"
    restored = store.restore_active()
    restored["messages"].append({"id": "fake"})
    restored["driver_name"] = "篡改2"
    assert store.snapshot_active()["messages"] == [] and store.snapshot_active()["driver_name"] == "Live"
    # restarted restore_active 仍是同一 active
    assert ConversationStore(tmp_path / "history").restore_active()["driver_name"] == "Live"


def test_category_mapping_and_labels_exported() -> None:
    expected = {
        "practice": "练习赛", "qualifying": "排位赛", "sprint_qualifying": "冲刺排位赛",
        "race": "正赛", "time_trial": "计时赛", "unknown": "未知会话",
    }
    assert CATEGORY_LABELS == expected
    assert ARCHIVE_REASON_LABELS == {
        "session_ended": "比赛结束", "category_changed": "切换比赛阶段",
        "new_session": "新会话", "manual_reset": "手动重置对话",
    }
    for t in (1, 2, 3, 4):
        assert classify_session_type(t) == "practice"
    for t in (5, 6, 7, 8, 9):
        assert classify_session_type(t) == "qualifying"
    for t in (10, 11, 12, 13, 14):
        assert classify_session_type(t) == "sprint_qualifying"
    for t in (15, 16, 17):
        assert classify_session_type(t) == "race"
    assert classify_session_type(18) == "time_trial"
    for t in (0, -1, 19, 99, None, "abc", True, 6.5):
        assert classify_session_type(t) == "unknown"
    assert classify_session_type("6") == "qualifying" and classify_session_type(6.0) == "qualifying"
    assert default_phase_label(17) == "正赛 R3" and default_phase_label(99) == "未知会话" and default_phase_label(None) == ""
    for good in ("his_20261231_231500_ab12cd", "his_abc_123", "his_demo"):
        assert is_valid_record_id(good)
    for bad in ("", "active", "../active", "his_../x", "his_abc.json", "his_ABC", "his_", "his_a", "HIS_abc_1", None, 123):
        assert not is_valid_record_id(bad), bad


# --------------------------------------------------------------------------- H4-10
def test_corrupted_files_do_not_break_restore_or_listing(tmp_path: Path) -> None:
    root = tmp_path / "history"
    store = ConversationStore(root)
    store.observe_telemetry(_meta("uid-good", 15, now=T0, driver_name="Good Driver"))
    store.append_message(_msg("good-1", text="完好记录"))
    archived = store.mark_session_end()
    good_id = archived["id"]
    sessions_dir = root / "sessions"
    # 1) 损坏 JSON；2) 有效 JSON 但结构不符；3) id 与文件名不一致；4) 非 JSON 杂项文件
    (sessions_dir / "his_corrupt_000.json").write_text("{ this is not json", encoding="utf-8")
    (sessions_dir / "his_wrong_shape_000.json").write_text(json.dumps({"schema": 1, "id": "his_wrong_shape_000", "status": "archived"}), encoding="utf-8")
    (sessions_dir / "his_mismatch_000.json").write_text(json.dumps(archived, ensure_ascii=False), encoding="utf-8")
    (sessions_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
    listed = store.list_sessions()
    assert [s["id"] for s in listed] == [good_id]
    assert store.get_session("his_corrupt_000") is None
    assert store.get_session("his_wrong_shape_000") is None
    assert store.get_session("his_mismatch_000") is None
    # 损坏的归档记录里即使含非法消息也被规范化/跳过，而不是抛异常
    broken_messages = dict(archived, id="his_broken_msg_001", messages=[{"role": "user", "text": "可以"}, "garbage", {"role": "hacker", "text": "x"}])
    (sessions_dir / "his_broken_msg_001.json").write_text(json.dumps(broken_messages, ensure_ascii=False), encoding="utf-8")
    listed_ids = [s["id"] for s in store.list_sessions()]
    assert good_id in listed_ids
    broken_detail = store.get_session("his_broken_msg_001")
    assert broken_detail is not None and [m["text"] for m in broken_detail["messages"]] == ["可以"]
    # 损坏的 active.json：新实例不崩，restore_active 返回 None，坏文件被隔离保留
    (root / "active.json").write_text("{ broken active", encoding="utf-8")
    fresh = ConversationStore(root)
    assert fresh.restore_active() is None and fresh.snapshot_active() is None
    surviving_ids = [s["id"] for s in fresh.list_sessions()]
    assert good_id in surviving_ids and "his_broken_msg_001" in surviving_ids
    assert len(surviving_ids) == 2
    quarantined = list(root.glob("active.json.corrupt-*"))
    assert len(quarantined) == 1 and quarantined[0].read_text(encoding="utf-8") == "{ broken active"
    # active.json 是合法 JSON 但类型不对：同样隔离降级
    (root / "active.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert ConversationStore(root).restore_active() is None
    # 之后仍可正常工作并重新创建 active
    res = fresh.observe_telemetry(_meta("uid-after-corrupt", 15, now=T0 + 99999, driver_name="After"))
    assert res["created"] is True and fresh.snapshot_active()["id"] == res["active"]["id"]
    # 损坏文件不会在 list_sessions（只读 GET）中被删除或改写
    assert (sessions_dir / "his_corrupt_000.json").exists()
    assert (sessions_dir / "his_corrupt_000.json").read_text(encoding="utf-8") == "{ this is not json"


def test_observe_missing_meta_does_not_downgrade_known_fields(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.observe_telemetry(_meta("uid-m", 6, now=T0, track_id=10, track_name="上海国际赛车场", driver_name="Keep Me", car_number=11, total_laps=58))
    # 后续遥测缺省字段（None/空）不覆盖已有值；session_type_id 缺失不把类别降级
    store.observe_telemetry({"session_uid": "uid-m", "session_type_id": None, "phase_label": "排位赛 Q2",
                             "track_id": None, "track_name": "", "driver_name": None, "team_name": None, "now": T0 + 100})
    active = store.snapshot_active()
    assert active["group"] == "qualifying" and active["phase_type_id"] == 6
    assert active["track_id"] == 10 and active["track_name"] == "上海国际赛车场" and active["driver_name"] == "Keep Me"
    assert active["car_number"] == 11 and active["total_laps"] == 58
    # 第一次观测只有类型 6（默认阶段“排位赛 Q2”），后续阶段继续追加而不丢历史
    assert active["phase_label"] == "排位赛 Q2" and active["phases"] == ["排位赛 Q2"]
    store.observe_telemetry({"session_uid": "uid-m", "session_type_id": 7, "now": T0 + 200})
    assert store.snapshot_active()["phases"] == ["排位赛 Q2", "排位赛 Q3"]


# --------------------------------------------------------------------------- H4-11 路由
def test_history_routes_smoke(tmp_path: Path) -> None:
    async def run() -> None:
        store = _store(tmp_path)
        store.observe_telemetry(_meta("uid-api", 15, now=T0, driver_name="API Driver", track_name="上海国际赛车场"))
        store.append_message(_msg("api-1", "user", "排位赛用中性胎？", source="voice"))
        store.append_message(_msg("api-2", "assistant", "排位赛没有中性胎，用软胎。", kind="reply"))
        live_id = store.snapshot_active()["id"]
        app = web.Application()
        register_history_routes(app, store)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        try:
            async with ClientSession() as session:
                base = f"http://127.0.0.1:{server.port}"
                # active 期间：列表为空；按 active id 取详情 404
                async with session.get(base + "/api/history/sessions") as resp:
                    assert resp.status == 200 and resp.content_type == "application/json"
                    assert resp.headers.get("Cache-Control") == "no-store"
                    body = await resp.json()
                    assert body == {"ok": True, "sessions": []}
                async with session.get(base + "/api/history/sessions/" + live_id) as resp:
                    assert resp.status == 404
                    body = await resp.json()
                    assert body["ok"] is False and body["message"]
                # 归档第二条（manual_reset），列表两条倒序
                store.rotate_for_reset(now=T0 + 500)
                store.append_message(_msg("api-3", "user", "重置后的新问题"))
                store.observe_telemetry(_meta("uid-api", 15, now=T0 + 510, driver_name="API Driver"))
                store.mark_session_end()
                archived_id = next(s["id"] for s in store.list_sessions() if s["archive_reason"] == "manual_reset")
                async with session.get(base + "/api/history/sessions") as resp:
                    body = await resp.json()
                    assert resp.status == 200 and body["ok"] is True
                    sessions = body["sessions"]
                    assert len(sessions) == 2 and {s["archive_reason"] for s in sessions} == {"manual_reset", "session_ended"}
                    assert sessions[0]["ended_at"] >= sessions[1]["ended_at"]
                    for item in sessions:
                        assert SUMMARY_FIELDS <= set(item)
                        assert "messages" not in item and "llm_api_key" not in json.dumps(item)
                async with session.get(base + "/api/history/sessions/" + archived_id) as resp:
                    body = await resp.json()
                    assert resp.status == 200 and body["ok"] is True
                    record = body["session"]
                    assert record["id"] == archived_id and record["status"] == "archived"
                    assert record["archive_reason"] == "manual_reset"
                    assert [m["text"] for m in record["messages"]] == ["排位赛用中性胎？", "排位赛没有中性胎，用软胎。"]
                    assert record["driver_name"] == "API Driver"
                    assert "llm_api_key" not in json.dumps(body)
                # 404：不存在的合法 id、当前 active
                for missing in ("his_missing_000", "his_not_archived_yet"):
                    async with session.get(base + "/api/history/sessions/" + missing) as resp:
                        assert resp.status == 404
                        body = await resp.json()
                        assert body["ok"] is False and body["message"]
                # 400：非法 ID / 路径穿越企图
                for bad in ("active.json", "his_UPPER", "his_bad.json", "..%2F..%2Fsecret", "his_..%2Factive", "his_a"):
                    async with session.get(base + "/api/history/sessions/" + bad) as resp:
                        assert resp.status in (400, 404), bad
                        ctype = resp.headers.get("Content-Type", "")
                        assert "application/json" in ctype, (bad, ctype)
                        body = await resp.json()
                        assert body["ok"] is False and body["message"]
                # 只读：没有写接口
                for method in (session.post, session.delete, session.put):
                    async with method(base + "/api/history/sessions/" + archived_id) as resp:
                        assert resp.status == 405
                    async with method(base + "/api/history/sessions") as resp:
                        assert resp.status == 405
        finally:
            await server.close()
    asyncio.run(run())


# --------------------------------------------------------------------------- H4-12 JS
def _run_node(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([NODE, *args], cwd=str(PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_history_js_syntax_and_pure_functions() -> None:
    if not NODE:
        pytest.skip("未找到 node 可执行文件（可用环境变量 GRIDMIND_NODE 指定）")
    js = PROJECT_ROOT / "pitwall" / "static" / "history.js"
    checked = _run_node(["--check", str(js)])
    assert checked.returncode == 0, checked.stderr
    script = r"""
const assert = require('assert');
const h = require('./pitwall/static/history.js');
// 所有对话 / 按车手：未知车手与未知赛道不编造
assert.strictEqual(h.displayDriver({}), '未知车手');
assert.strictEqual(h.displayDriver({driver_name: '   '}), '未知车手');
assert.strictEqual(h.displayDriver({driver_name: 'Player One'}), 'Player One');
assert.strictEqual(h.displayTrack({}), '未知赛道');
assert.strictEqual(h.displayTrack({track_id: 10}), '赛道 #10');
assert.strictEqual(h.displayTrack({track_id: 0, track_name: ''}), '赛道 #0');
assert.strictEqual(h.displayTrack({track_id: 10, track_name: '上海国际赛车场'}), '上海国际赛车场');
// 类别与归档原因标签
assert.strictEqual(h.categoryLabel({group: 'sprint_qualifying'}), '冲刺排位赛');
assert.strictEqual(h.categoryLabel({group: 'unknown', category_label: null}), '未知会话');
assert.strictEqual(h.categoryLabel({group: 'race', category_label: '正赛'}), '正赛');
assert.strictEqual(h.reasonLabel({archive_reason: 'manual_reset', archive_reason_label: '手动重置对话'}), '手动重置对话');
assert.strictEqual(h.reasonLabel({archive_reason: 'category_changed'}), '切换比赛阶段');
assert.strictEqual(h.reasonLabel({archive_reason: 'new_session'}), '新会话');
assert.strictEqual(h.reasonLabel({archive_reason: 'session_ended'}), '比赛结束');
// 来源：文字 / 语音 / 主动 / 固定播报
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'user', kind: 'reply', source: 'text'})), '文字');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'user', kind: 'reply', source: 'voice'})), '语音');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'assistant', kind: 'reply', source: 'voice'})), '语音');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'assistant', kind: 'proactive', source: 'text'})), '主动');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'assistant', kind: 'reply', meta: {direct: true, source: 'text'}})), '固定播报');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'assistant', kind: 'fixed', meta: {}})), '固定播报');
assert.strictEqual(h.originLabel(h.messageOrigin({role: 'system', kind: 'alert'})), '文字');
// 按车手分组：未知车手单列一组；组顺序按最新记录；组内保持倒序
const sessions = [
  {id: 'his_1', driver_name: 'Player One', archive_reason: 'session_ended'},
  {id: 'his_2', driver_name: null, archive_reason: 'manual_reset'},
  {id: 'his_3', driver_name: 'Player One', archive_reason: 'new_session'},
  {id: 'his_4', driver_name: '', archive_reason: 'category_changed'},
  {id: 'his_5', driver_name: '另一个车手', archive_reason: 'session_ended'},
];
const groups = h.groupByDriver(sessions);
assert.deepStrictEqual(groups.map(g => g.name), ['Player One', '未知车手', '另一个车手']);
assert.deepStrictEqual(groups.map(g => g.sessions.map(s => s.id)), [['his_1', 'his_3'], ['his_2', 'his_4'], ['his_5']]);
assert.strictEqual(groups[1].unknown, true);
assert.deepStrictEqual(h.groupByDriver([]), []);
// 本页源码不使用 innerHTML / eval 等危险 API
const fs = require('fs');
const src = fs.readFileSync('./pitwall/static/history.js', 'utf8');
const code = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
for (const banned of ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function']) {
  assert.strictEqual(code.includes(banned), false, 'history.js must not contain ' + banned);
}
const external = src.match(/https?:\/\/(?!www\.w3\.org\/2000\/svg)[^\s'"`]+/g) || [];
assert.deepStrictEqual(external, [], 'history.js must not reference external URLs');
console.log('history.js pure checks OK');
"""
    result = _run_node(["-e", script])
    assert result.returncode == 0, result.stderr or result.stdout
    assert "history.js pure checks OK" in result.stdout


def test_history_page_assets_are_self_contained() -> None:
    static_dir = PROJECT_ROOT / "pitwall" / "static"
    html = (static_dir / "history.html").read_text(encoding="utf-8")
    css = (static_dir / "history.css").read_text(encoding="utf-8")
    js = (static_dir / "history.js").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/history.css">' in html
    assert '<script src="/history.js" defer></script>' in html
    assert 'href="/"' in html and "返回赛控台" in html and "历史会话" in html
    assert "关闭软件或刷新" in html and "不会归档" in html and "手动重置" in html
    for banned in ("//cdn", "@import", "url(http", "src=\"http", "href=\"http"):
        assert banned not in html and banned not in css and banned not in js
    # 仅允许 SVG 命名空间标识符（不是网络请求）
    import re
    for text in (html, js):
        external = [u for u in re.findall(r"https?://[^\s\"'<>)]+", text) if not u.startswith("http://www.w3.org/2000/svg")]
        assert external == [], external
    import re as _re
    js_code = _re.sub(r"/\*.*?\*/", "", js, flags=_re.S)
    js_code = _re.sub(r"(?m)^\s*//.*$", "", js_code)
    for banned in ("innerHTML", "eval(", "new Function"):
        assert banned not in js_code
    assert "暂无归档会话" in js and "手动重置对话" in js
    assert "按车手" in html and "所有对话" in html


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
