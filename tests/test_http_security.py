"""Interface-level tests for the loopback UI's cross-site write protection.

Uses a real aiohttp server/middleware and the real settings/action/import
handlers bound to a temporary Config/CareerStore; never touches real data/.
"""
from __future__ import annotations

import asyncio
import json
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, WSServerHandshakeError
from aiohttp import web
from aiohttp.test_utils import TestServer

from pitwall.career import CareerStore
from pitwall.config import Config, MASK
from pitwall.main import GridMindServer
from pitwall.service import EngineerService
from pitwall.telemetry.state import RaceState
from pitwall.vision import VisionService


async def _fixture(tmp_path: Path):
    srv = GridMindServer.__new__(GridMindServer)
    srv.args = Namespace(host="127.0.0.1")
    srv.port = 0
    cfg = Config(tmp_path / "config.json")
    cfg.update({"gear": "standard", "llm_base_url": "https://api.deepseek.com", "llm_model": "deepseek-flash", "llm_api_key": "sk-http-test"})
    srv.config = cfg
    srv.service = EngineerService(cfg, RaceState(), mock=True)
    srv.audio = None
    srv.ws_clients = set()
    srv.store = CareerStore(
        careers_dir=tmp_path / "careers", index_path=tmp_path / "careers" / "index.json",
        evidence_dir=tmp_path / "evidence", assets_dir=tmp_path / "assets", config_path=tmp_path / "config.json",
    )
    srv.vision = VisionService(cfg, srv.store)
    app = web.Application(middlewares=[srv._local_request_guard])  # noqa: SLF001
    app.router.add_post("/api/settings", srv._api_settings)  # noqa: SLF001
    app.router.add_post("/api/action", srv._api_action)  # noqa: SLF001
    app.router.add_post("/api/import/{scope}", srv._api_import)  # noqa: SLF001
    app.router.add_get("/ws", srv._ws_handler)  # noqa: SLF001
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    srv.port = int(server.port)
    return srv, server


def test_settings_rejects_cross_site_dns_rebinding_and_non_json_writes(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        good_origin = f"http://127.0.0.1:{port}"
        payload = json.dumps({"llm_base_url": "https://evil.example/v1", "llm_model": "steal-key", "llm_api_key": "sk-attacker", "gear": "detailed"}).encode()
        cases = [
            ({"Origin": "https://evil.example", "Content-Type": "text/plain"}, 403),  # simple cross-site POST, no CORS preflight
            ({"Origin": "null", "Content-Type": "application/json"}, 403),
            ({"Origin": f"http://127.0.0.1:{port + 1}", "Content-Type": "application/json"}, 403),
            ({"Origin": f"https://127.0.0.1:{port}", "Content-Type": "application/json"}, 403),
            ({"Origin": "http://evil.example@127.0.0.1:" + str(port), "Content-Type": "application/json"}, 403),
            ({"Origin": "http://127.0.0.1.evil.example", "Content-Type": "application/json"}, 403),
            ({"Origin": good_origin, "Content-Type": "text/plain"}, 415),
            ({"Origin": good_origin, "Content-Type": "application/x-www-form-urlencoded"}, 415),
            ({"Content-Type": "application/json"}, 403),  # no Origin/Fetch Metadata
            ({"Content-Type": "text/plain"}, 403),
            ({"Origin": "https://evil.example", "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"}, 403),
            ({"Content-Type": "application/json", "Sec-Fetch-Site": "same-site"}, 403),  # e.g. another localhost port
            ({"Origin": good_origin, "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"}, 403),
            ({"Origin": good_origin, "Content-Type": "application/json", "Host": f"evil.example:{port}"}, 403),  # DNS rebinding
            ({"Origin": good_origin, "Content-Type": "application/json", "Host": f"127.0.0.1:{port + 1}"}, 403),
        ]
        async with ClientSession() as session:
            for headers, expected in cases:
                async with session.post(f"http://127.0.0.1:{port}/api/settings", data=payload, headers=headers) as resp:
                    assert resp.status == expected, (headers, resp.status, await resp.text())
        assert srv.config.get("llm_base_url") == "https://api.deepseek.com"
        assert srv.config.get("llm_model") == "deepseek-flash"
        assert srv.config.get("llm_api_key") == "sk-http-test"
        assert srv.config.get("gear") == "standard"
        # Nothing was persisted by a rejected request either.
        disk = Config(tmp_path / "config.json")
        assert disk.get("llm_base_url") == "https://api.deepseek.com" and disk.get("llm_api_key") == "sk-http-test" and disk.get("gear") == "standard"
        await server.close()
    asyncio.run(run())


def test_same_origin_valid_settings_work_and_keep_secret_placeholder_safe(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        headers = {"Origin": origin, "Content-Type": "application/json; charset=utf-8", "Sec-Fetch-Site": "same-origin"}
        async with ClientSession() as session:
            async with session.post(f"http://127.0.0.1:{port}/api/settings", data=json.dumps({"gear": "detailed", "llm_api_key": MASK}), headers=headers) as resp:
                assert resp.status == 200, await resp.text()
                body = await resp.json()
                assert body["ok"] is True and body["settings"]["gear"] == "detailed"
                assert body["settings"]["llm_api_key"] == MASK
                assert resp.headers.get("X-Content-Type-Options") == "nosniff"
                assert resp.headers.get("X-Frame-Options") == "DENY"
                assert "access-control-allow-origin" not in resp.headers
            assert srv.config.get("gear") == "detailed" and srv.config.get("llm_api_key") == "sk-http-test"
            # Both loopback names are valid when Host and Origin agree on the listening port.
            async with session.post(
                f"http://127.0.0.1:{port}/api/settings", data=json.dumps({"gear": "concise"}),
                headers={"Origin": f"http://localhost:{port}", "Host": f"localhost:{port}", "Content-Type": "application/json"},
            ) as resp:
                assert resp.status == 200 and srv.config.get("gear") == "concise"
        await server.close()
    asyncio.run(run())


def test_action_rejects_cross_site_and_requires_json_but_accepts_same_origin(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        url = f"http://127.0.0.1:{port}/api/action"
        body = json.dumps({"action": "set_gear", "gear": "concise"}).encode()
        async with ClientSession() as session:
            for headers, expected in [
                ({"Origin": "https://evil.example", "Content-Type": "text/plain"}, 403),
                ({"Origin": "null", "Content-Type": "application/json"}, 403),
                ({"Content-Type": "application/json"}, 403),
                ({"Origin": origin, "Content-Type": "text/plain"}, 415),
                ({"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"}, 403),
            ]:
                async with session.post(url, data=body, headers=headers) as resp:
                    assert resp.status == expected, (headers, await resp.text())
                assert srv.config.get("gear") == "standard"
            async with session.post(url, data=body, headers={"Origin": origin, "Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"}) as resp:
                assert resp.status == 200, await resp.text()
                assert (await resp.json())["ok"] is True and srv.config.get("gear") == "concise"
        await server.close()
    asyncio.run(run())


def test_backup_import_rejects_cross_site_or_wrong_content_type(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        url = f"http://127.0.0.1:{port}/api/import/backup"
        raw = b"PK\x03\x04not-a-real-backup"
        async with ClientSession() as session:
            for headers, expected in [
                ({"Origin": "https://evil.example", "Content-Type": "application/zip"}, 403),
                ({"Origin": "https://evil.example", "Content-Type": "text/plain"}, 403),
                ({"Content-Type": "application/zip"}, 403),
                ({"Origin": origin, "Content-Type": "text/plain"}, 415),
                ({"Origin": origin, "Content-Type": "application/json"}, 415),
                ({"Origin": origin, "Content-Type": "application/zip", "Sec-Fetch-Site": "cross-site"}, 403),
            ]:
                async with session.post(url, data=raw, headers=headers) as resp:
                    assert resp.status == expected, (headers, await resp.text())
            # Correct same-origin ZIP request reaches the real import validator (fails safely on invalid archive).
            async with session.post(url, data=raw, headers={"Origin": origin, "Content-Type": "application/zip", "Sec-Fetch-Site": "same-origin"}) as resp:
                assert resp.status == 400, await resp.text()
                data = await resp.json()
                assert data["ok"] is False and "GRIDMIND 导出包" in data["message"]
        await server.close()
    asyncio.run(run())


def test_websocket_handshake_requires_same_origin(tmp_path: Path) -> None:
    async def run() -> None:
        srv, server = await _fixture(tmp_path)
        port = srv.port
        origin = f"http://127.0.0.1:{port}"
        ws_url = f"ws://127.0.0.1:{port}/ws"
        async with ClientSession() as session:
            for headers in ({"Origin": "https://evil.example"}, {}):
                with pytest.raises(WSServerHandshakeError) as err:
                    await session.ws_connect(ws_url, headers=headers)
                assert err.value.status == 403
            async with session.ws_connect(ws_url, headers={"Origin": origin}) as ws:
                msg = await ws.receive_json(timeout=3)
                assert msg["type"] == "snapshot" and msg["state"]["app"]["name"] == "GRIDMIND"
        await server.close()
    asyncio.run(run())
