from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from pitwall.config import Config
from pitwall.history import ConversationStore
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from test_session_modes import mutate
from test_state_service import UID, feed, full_packets, session_data, wrap


class _Audio:
    def __init__(self) -> None:
        self.speaking = False
        self.cancelled = 0

    def set_speech_token(self, token: int) -> None:
        pass

    def cancel_speech(self) -> None:
        self.cancelled += 1
        self.speaking = False

    def enqueue_ack(self) -> None:
        pass

    def enqueue_speech(self, piece: str, generation: int) -> None:
        self.speaking = True

    def status(self) -> dict[str, Any]:
        return {"speaking": self.speaking, "listening": False, "level": 0.0}


def _cfg(tmp_path: Path) -> Config:
    cfg = Config(tmp_path / "config.json")
    cfg.set_runtime("dialogue_style", "default")
    cfg.set_runtime("tts_enabled", True)
    return cfg


async def _wait_idle(svc: EngineerService, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if svc._current_task is None:  # noqa: SLF001
            await asyncio.sleep(0)
            return
        await asyncio.sleep(0.01)
    raise AssertionError("generation did not finish")


def _feed_service(svc: EngineerService, packets: list[dict[str, Any]], now: float | None = None) -> None:
    for packet in packets:
        svc.consume_parsed_packet(packet)


def test_active_conversation_survives_restart_and_exit_does_not_archive(tmp_path: Path) -> None:
    async def run() -> None:
        store = ConversationStore(tmp_path / "history")
        cfg = _cfg(tmp_path)
        state = RaceState()
        audio = _Audio()
        svc = EngineerService(cfg, state, audio=audio, mock=True, history_store=store)
        _feed_service(svc, full_packets())
        await svc.submit_text("测试重启前的提问", source="text")
        await _wait_idle(svc)
        snap = store.snapshot_active()
        assert snap is not None
        texts = [m["text"] for m in snap["messages"]]
        assert "测试重启前的提问" in texts and len(texts) >= 2
        assert store.list_sessions() == []
        first_id = snap["id"]
        await svc.shutdown()  # graceful application exit: must NOT archive
        assert store.list_sessions() == []
        assert store.restore_active()["id"] == first_id

        # Simulate a full process restart with a new Config/Store/Service.
        store2 = ConversationStore(tmp_path / "history")
        cfg2 = _cfg(tmp_path)
        svc2 = EngineerService(cfg2, RaceState(), audio=_Audio(), mock=True, history_store=store2)
        assert any(m.get("text") == "测试重启前的提问" for m in svc2.messages)
        assert any(m.get("role") == "assistant" and not m.get("pending") for m in svc2.messages)
        assert svc2._history_active_id == first_id  # noqa: SLF001
        _feed_service(svc2, full_packets())
        snap2 = store2.snapshot_active()
        assert snap2["id"] == first_id and len(snap2["messages"]) >= len(texts)
        await svc2.submit_text("重启后的继续提问", source="text")
        await _wait_idle(svc2)
        snap3 = store2.snapshot_active()
        all_texts = [m["text"] for m in snap3["messages"]]
        assert "测试重启前的提问" in all_texts and "重启后的继续提问" in all_texts
        assert store2.list_sessions() == []
        await svc2.shutdown()

    asyncio.run(run())


def test_force_reset_archives_old_with_manual_reset_reason_and_starts_new_active(tmp_path: Path) -> None:
    async def run() -> None:
        store = ConversationStore(tmp_path / "history")
        svc = EngineerService(_cfg(tmp_path), RaceState(), audio=_Audio(), mock=True, history_store=store)
        _feed_service(svc, full_packets())
        await svc.submit_text("重置之前的旧对话", source="text")
        await _wait_idle(svc)
        old_id = store.snapshot_active()["id"]
        await svc.clear_chat()
        sessions = store.list_sessions()
        assert len(sessions) == 1 and sessions[0]["id"] == old_id
        assert sessions[0]["archive_reason"] == "manual_reset"
        assert sessions[0]["archive_reason_label"] == "手动重置对话"
        assert any(m["text"] == "重置之前的旧对话" for m in store.get_session(old_id)["messages"])
        new_active = store.snapshot_active()
        assert new_active is not None and new_active["id"] != old_id and new_active["messages"] == []
        await svc.submit_text("重置之后的新提问", source="text")
        await _wait_idle(svc)
        new_active = store.snapshot_active()
        new_texts = [m["text"] for m in new_active["messages"]]
        assert "重置之后的新提问" in new_texts and "重置之前的旧对话" not in new_texts
        await svc.shutdown()
        assert len(store.list_sessions()) == 1  # shutdown still does not archive

    asyncio.run(run())


def test_q_phases_share_one_record_and_category_or_uid_change_archives(tmp_path: Path) -> None:
    async def run() -> None:
        store = ConversationStore(tmp_path / "history")
        svc = EngineerService(_cfg(tmp_path), RaceState(), audio=_Audio(), mock=True, history_store=store)
        # Q1 -> Q2 -> Q3 same UID/category: one qualifying archive, chat continues.
        _feed_service(svc, mutate(full_packets(), session_type=5))
        await svc.submit_text("Q1 的一个问题", source="text")
        await _wait_idle(svc)
        q_id = store.snapshot_active()["id"]
        _feed_service(svc, mutate([wrap(1, session_data(m_sessionType=6), uid=UID)], session_type=6))
        assert store.snapshot_active()["id"] == q_id
        assert store.list_sessions() == []
        _feed_service(svc, mutate([wrap(1, session_data(m_sessionType=7), uid=UID)], session_type=7))
        active = store.snapshot_active()
        assert active["id"] == q_id and active["group"] == "qualifying"
        assert active["phases"] == ["排位赛 Q1", "排位赛 Q2", "排位赛 Q3"]
        assert store.list_sessions() == []
        # Same UID switches category to race -> old archived category_changed, live resets.
        _feed_service(svc, mutate([wrap(1, session_data(m_sessionType=15), uid=UID)], session_type=15))
        archived = store.list_sessions()
        assert len(archived) == 1 and archived[0]["id"] == q_id and archived[0]["archive_reason"] == "category_changed"
        assert store.snapshot_active()["group"] == "race" and store.snapshot_active()["id"] != q_id
        assert not any(m.get("text") == "Q1 的一个问题" for m in svc.messages)
        await svc.submit_text("正赛的新问题", source="text")
        await _wait_idle(svc)
        race_id = store.snapshot_active()["id"]
        race_texts = [m["text"] for m in store.snapshot_active()["messages"]]
        assert "正赛的新问题" in race_texts and "Q1 的一个问题" not in race_texts
        # New UID starts another record, archiving the old race as new_session.
        _feed_service(svc, [wrap(1, session_data(m_sessionType=15, m_trackId=1), uid=UID + 7)])
        sessions = store.list_sessions()
        assert {s["archive_reason"] for s in sessions[:2]} == {"new_session", "category_changed"}
        assert sessions[0]["id"] == race_id and sessions[0]["archive_reason"] == "new_session"
        await svc.shutdown()

    asyncio.run(run())


def test_send_event_archives_with_metadata_and_no_shutdown_archive(tmp_path: Path) -> None:
    async def run() -> None:
        store = ConversationStore(tmp_path / "history")
        svc = EngineerService(_cfg(tmp_path), RaceState(), audio=_Audio(), mock=True, history_store=store)
        _feed_service(svc, full_packets())
        await svc.submit_text("正赛中段的问题", source="text")
        await _wait_idle(svc)
        before_id = store.snapshot_active()["id"]
        assert store.snapshot_active()["driver_name"] == "Player One"
        assert store.snapshot_active()["track_name"] == "斯帕-弗朗科尔尚赛道"
        assert store.snapshot_active()["total_laps"] == 58
        svc.consume_parsed_packet(wrap(3, {"event_code": "SEND", "event_name": "Session Ended", "details": {}}))
        await asyncio.sleep(0)
        sessions = store.list_sessions()
        assert len(sessions) == 1 and sessions[0]["id"] == before_id
        assert sessions[0]["archive_reason"] == "session_ended" and sessions[0]["archive_reason_label"] == "比赛结束"
        detail = store.get_session(before_id)
        assert detail["driver_name"] == "Player One" and detail["team_name"] == "My Team"
        assert detail["track_name"] == "斯帕-弗朗科尔尚赛道" and detail["category_label"] == "正赛"
        assert detail["ended_at"] is not None and detail["started_at"] is not None
        assert any(m["text"] == "正赛中段的问题" for m in detail["messages"])
        await svc.shutdown()
        assert len(store.list_sessions()) == 1  # no duplicate archive on app exit

    asyncio.run(run())
