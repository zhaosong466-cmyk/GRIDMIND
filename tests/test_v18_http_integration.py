from __future__ import annotations

import asyncio
import json
import time
from argparse import Namespace
from pathlib import Path

from aiohttp import ClientSession

from pitwall.config import Config
from pitwall.history import ConversationStore
from pitwall.main import GridMindServer
from pitwall.service import EngineerService
from pitwall.strategy import StrategyStore
from pitwall.telemetry.state import RaceState
from test_state_service import feed, full_packets


def test_history_and_strategy_pages_and_apis_are_wired_on_real_route_table(tmp_path: Path) -> None:
    async def run() -> None:
        srv = GridMindServer.__new__(GridMindServer)
        srv.args = Namespace(host="127.0.0.1", port=0)
        srv.port = 0
        srv.config = Config(tmp_path / "config.json")
        srv.state = RaceState()
        srv.store = None
        srv.audio = None
        srv.ws_clients = set()
        srv.runner = None
        srv.history_store = ConversationStore(tmp_path / "history")
        srv.strategy_store = StrategyStore(tmp_path / "strategy")
        srv.service = EngineerService(
            srv.config, srv.state, mock=True,
            history_store=srv.history_store, strategy_store=srv.strategy_store,
        )
        # Prepare one real archived history record.
        srv.history_store.observe_telemetry({"session_uid": "uid-http", "session_type_id": 5, "phase_label": "排位赛 Q2", "driver_name": "HTTP Driver", "track_id": 10, "track_name": "斯帕-弗朗科尔尚赛道"})
        srv.history_store.append_message({"id": "u1", "role": "user", "text": "历史里的问题", "kind": "reply", "created_at": time.time()})
        srv.history_store.append_message({"id": "a1", "role": "assistant", "text": "历史里的回答", "kind": "reply", "created_at": time.time()})
        archived = srv.history_store.rotate_for_reset()
        assert archived is not None and archived["archive_reason"] == "manual_reset"
        await srv._setup_http()  # noqa: SLF001
        origin = f"http://127.0.0.1:{srv.port}"
        headers = {"Origin": origin, "Content-Type": "application/json"}
        try:
            async with ClientSession() as session:
                # Pages and static assets are reachable from the production route table.
                for path, needle in (("/history", "历史会话"), ("/history.html", "历史会话"), ("/strategy", "比赛策略"), ("/strategy.html", "比赛策略")):
                    async with session.get(origin + path) as resp:
                        body = await resp.text()
                        assert resp.status == 200, (path, resp.status)
                        assert needle in body
                for path in ("/history.css", "/history.js", "/strategy.css", "/strategy.js"):
                    async with session.get(origin + path) as resp:
                        assert resp.status == 200 and len(await resp.read()) > 100, path
                # History API returns only archived records, with manual_reset reason and full detail.
                async with session.get(origin + "/api/history/sessions") as resp:
                    data = await resp.json()
                    assert data["ok"] is True and len(data["sessions"]) == 1
                    summary = data["sessions"][0]
                    assert summary["archive_reason"] == "manual_reset" and summary["archive_reason_label"] == "手动重置对话"
                    assert summary["driver_name"] == "HTTP Driver" and summary["track_name"] == "斯帕-弗朗科尔尚赛道"
                async with session.get(origin + "/api/history/sessions/" + summary["id"]) as resp:
                    detail = (await resp.json())["session"]
                    assert [m["text"] for m in detail["messages"]] == ["历史里的问题", "历史里的回答"]
                # Strategy endpoints via the real app: manual -> edit draft -> save/lock -> second edit rejected.
                async with session.get(origin + "/api/strategy") as resp:
                    first = await resp.json()
                    assert first["ok"] is True and first["state"]["scene"]["has_live_race"] is False
                plans = [{"id": "A", "compounds": ["SOFT", "MEDIUM"], "pit_laps": [19]}]
                async with session.post(origin + "/api/strategy/manual", data=json.dumps({"total_laps": 58}), headers=headers) as resp:
                    assert resp.status == 200 and (await resp.json())["ok"] is True
                async with session.post(origin + "/api/strategy/draft", data=json.dumps({"total_laps": 58, "plans": plans}), headers=headers) as resp:
                    assert resp.status == 200 and (await resp.json())["ok"] is True
                async with session.post(origin + "/api/strategy/save", data="{}", headers=headers) as resp:
                    saved = await resp.json()
                    assert resp.status == 200 and saved["ok"] is True and saved["state"]["saved"]["locked"] is True
                    assert saved["state"]["saved"]["plans"][0]["compounds"] == ["SOFT", "MEDIUM"]
                async with session.post(origin + "/api/strategy/draft", data=json.dumps({"total_laps": 58, "plans": [{"id": "A", "compounds": ["MEDIUM", "HARD"], "pit_laps": [20]}]}), headers=headers) as resp:
                    assert resp.status == 409 and (await resp.json())["ok"] is False
                # Locked strategy is now visible to the service AI context builder (not the draft).
                ctx = srv.service._strategy_context_block(kind="reply", user_text="Plan A 怎么安排？", trigger=None, control_feedback=None)  # noqa: SLF001
                assert ctx is not None and "SOFT 1-19圈" in ctx and "MEDIUM 20-58圈" in ctx
        finally:
            if srv.runner is not None:
                await srv.runner.cleanup()
        await srv.service.shutdown()

    asyncio.run(run())


def test_live_strategy_context_helper_exposes_only_valid_live_race() -> None:
    srv = GridMindServer.__new__(GridMindServer)
    srv.state = RaceState()
    assert srv._strategy_live_context() is None  # noqa: SLF001
    now = time.time()
    feed(srv.state, full_packets(lap=10), now)
    live = srv._strategy_live_context()  # noqa: SLF001
    assert live is not None and live["total_laps"] == 58 and live["track_id"] == 10
    assert live["session_uid"] and live["track_name"] == "斯帕-弗朗科尔尚赛道"
    # Stale telemetry must not unlock the strategy editor.
    assert srv._strategy_live_context(srv.state.snapshot(now + 10.0)) is None  # noqa: SLF001
