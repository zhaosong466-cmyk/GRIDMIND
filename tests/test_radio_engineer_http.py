from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from aiohttp import ClientSession

from pitwall.config import Config
from pitwall.main import GridMindServer
from pitwall.service import EngineerService
from pitwall.styles import STYLE_REGISTRY
from pitwall.telemetry.state import RaceState


def test_real_http_styles_lists_and_persists_all_new_engineers(tmp_path: Path) -> None:
    import asyncio

    new_ids = ("bono_mercedes", "adami_ferrari", "bozzi_ferrari")
    for sid in new_ids:
        assert sid in STYLE_REGISTRY

    async def run() -> None:
        srv = GridMindServer.__new__(GridMindServer)
        srv.args = Namespace(host="127.0.0.1", port=0)
        srv.port = 0
        cfg = Config(tmp_path / "http.json")
        placeholder = "unit-test-placeholder-not-a-real-credential"
        cfg.update({"llm_api_key": placeholder})
        srv.config = cfg
        srv.service = EngineerService(cfg, RaceState(), mock=True)
        srv.audio = None
        srv.ws_clients = set()
        srv.runner = None
        srv.store = None
        await srv._setup_http()  # production route table, not a catch-all stub
        origin = f"http://127.0.0.1:{srv.port}"
        headers = {"Origin": origin, "Content-Type": "application/json"}
        try:
            async with ClientSession() as session:
                async with session.get(f"{origin}/api/styles") as r:
                    assert r.status == 200
                    raw = await r.text()
                    assert placeholder not in raw
                    data = json.loads(raw)
                public = {x["id"]: x for x in data["styles"]}
                assert all(sid in public for sid in new_ids)
                assert public["bono_mercedes"]["short_label"] == "Bono 风格"
                assert public["adami_ferrari"]["short_label"] == "Adami 风格 🤡"
                assert public["bozzi_ferrari"]["short_label"] == "Bozzi 风格 🤡"
                assert "马戏团表演" in public["adami_ferrari"]["circus_notice"]
                assert "马戏团表演" in public["bozzi_ferrari"]["circus_notice"]
                assert public["bono_mercedes"]["circus_notice"] == ""
                assert public["gp_lambiase"]["circus_notice"] == ""
                assert all(public[sid]["exemplar_count"] >= 28 for sid in new_ids)

                for sid in new_ids:
                    async with session.post(f"{origin}/api/styles/select", data=json.dumps({"style_id": sid}), headers=headers) as r:
                        assert r.status == 200
                        payload = await r.json()
                        assert payload["ok"] and payload["active"] == sid
                        assert placeholder not in json.dumps(payload)
                    assert Config(srv.config.path).get("dialogue_style") == sid
                    assert srv.service.ui_state()["ai"]["dialogue_style"] == sid
        finally:
            await srv.runner.cleanup()

    asyncio.run(run())
